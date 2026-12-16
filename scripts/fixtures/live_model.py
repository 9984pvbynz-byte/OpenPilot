"""Shared opt-in acceptance: one pinned planning channel, no writes to the user profile."""

from contextlib import closing
import sqlite3

from openpilot_runtime.model_provider import (
    ChannelConfig, ModelProviderError, ModelProviderService, ModelStore, WindowsCredentialManager, default_data_path,
)
from openpilot_runtime.model_provider.openai_compatible import OpenAICompatibleAdapter


def configured_channel():
    try:
        with closing(sqlite3.connect(default_data_path().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("""
                SELECT r.channel_id, c.document FROM model_routes r LEFT JOIN model_channels c ON r.channel_id=c.id
                WHERE (kind='role' AND route_key='planning') OR kind='default'
                ORDER BY CASE WHEN kind='role' THEN 0 ELSE 1 END LIMIT 1
            """).fetchone()
        if not row:
            raise ModelProviderError("ROUTE_NOT_CONFIGURED", "Configure a planning or default channel first.")
        channel = ChannelConfig.model_validate_json(row[1])
    except (sqlite3.Error, ValueError, TypeError, OSError):
        raise ModelProviderError("CHANNEL_UNAVAILABLE", "Check the local planning channel configuration.") from None
    if channel.id != row[0] or not channel.enabled or channel.provider_id != "openai-compatible":
        raise ModelProviderError("INVALID_CHANNEL", "An enabled compatible planning channel is required.")
    return channel


class ReadOnlyCredentials:
    def __init__(self, channel):
        self.channel = channel

    def get(self, reference):
        if not reference or reference != self.channel.api_key_reference or configured_channel() != self.channel:
            raise ModelProviderError("CHANNEL_CHANGED", "Planning channel changed during acceptance.")
        return WindowsCredentialManager().get(reference)

    def exists(self, reference):
        return bool(reference and reference == self.channel.api_key_reference
                    and configured_channel() == self.channel and WindowsCredentialManager().exists(reference))

    def put(self, *args):
        raise ModelProviderError("ACCESS_DENIED", "No credential changes during acceptance.")

    delete = put


class LiveAdapter(OpenAICompatibleAdapter):
    def __init__(self, channel, audit):
        self.channel, self.audit = channel, audit
        self.usage_requests = 0
        self.tokens = dict.fromkeys(("prompt_tokens", "completion_tokens", "total_tokens"), 0)

    def generate(self, channel, request, api_key=None):
        if channel != self.channel or configured_channel() != self.channel or not request.output_schema:
            raise ModelProviderError("CHANNEL_CHANGED", "Only the selected planning channel may run.")
        self.audit("request")
        try:
            result = super().generate(channel, request, api_key)
        except ModelProviderError as error:
            self.audit(error.code)
            raise
        # The compatible adapter has validated and normalized these counters.
        # Keep only totals, never the response, messages or channel credentials.
        if result.usage is not None:
            self.usage_requests += 1
            for key in self.tokens:
                self.tokens[key] += result.usage[key]
        self.audit("response")
        return result


def isolated_models(audit):
    channel = configured_channel()
    store = ModelStore(":memory:")
    store.create_channel(channel)
    store.assign_route("default", "", channel.id)
    return ModelProviderService(store, ReadOnlyCredentials(channel)), LiveAdapter(channel, audit)
