"""Provider configuration, routing and credential coordination without HTTP or SDKs."""

from __future__ import annotations

from collections import OrderedDict
from datetime import UTC, datetime
from threading import Lock
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from .contracts import (
    CREDENTIAL_PREFIX, MODEL_ROLES, ChannelConfig, ChannelCreate, ChannelUpdate, ModelProviderError,
    canonical_id, validated_base_url,
)
from .credentials import CredentialManager, validated_secret
from .registry import ProviderRegistry
from .router import ModelRouter
from .storage import ModelStore


def _require_trusted_endpoint(base_url: str) -> None:
    try:
        validated_base_url(base_url)
    except ValueError:
        raise ModelProviderError("INVALID_BASE_URL", "This model endpoint is not trusted on this machine.") from None


class ModelProviderService:
    def __init__(self, store: ModelStore, credentials: CredentialManager, registry: ProviderRegistry | None = None):
        self.store, self.credentials = store, credentials
        self.registry = registry or ProviderRegistry()
        self.router = ModelRouter(store, self.registry)
        # Only admit alternate IDs observed for this exact channel revision. This
        # bounded, in-memory catalog is needed at task creation, never for replay.
        self._catalog_lock = Lock()
        self._catalog: OrderedDict[str, tuple[datetime, frozenset[str]]] = OrderedDict()

    def remember_models(self, channel: ChannelConfig, models: list[dict[str, str]]) -> None:
        ids = frozenset(item["id"] for item in models)
        with self._catalog_lock:
            self._catalog[channel.id] = (channel.updated_at, ids)
            self._catalog.move_to_end(channel.id)
            if len(self._catalog) > 16:
                self._catalog.popitem(last=False)

    def validate_task_model(self, db, channel_id: str, model_id: str, channel_updated_at: str) -> None:
        # The task transaction already owns the shared connection: no nested
        # BEGIN, credential lookup, or provider request here.
        channel = self.store._get(db, channel_id)
        self.router.validate_channel(channel, ("text_generation", "structured_output"))
        if channel.model_dump(mode="json")["updated_at"] != channel_updated_at:
            raise ModelProviderError("CHANNEL_CHANGED", "The selected channel has changed.")
        if model_id != channel.model_id:
            with self._catalog_lock:
                entry = self._catalog.get(channel.id)
                if not entry or entry[0] != channel.updated_at or model_id not in entry[1]:
                    raise ModelProviderError("MODEL_NOT_LISTED", "Refresh the available models and select again.")

    def list_providers(self):
        return self.registry.list_providers()

    @staticmethod
    def _store(callback):
        try:
            return callback()
        except ModelProviderError:
            raise
        except Exception:
            raise ModelProviderError("STORAGE_UNAVAILABLE", "The model configuration operation could not be completed.") from None

    def list_channels(self):
        return self._store(self.store.list_channels)

    def get_channel(self, channel_id: str) -> ChannelConfig:
        canonical_id(channel_id)
        return self._store(lambda: self.store.get_channel(channel_id))

    def create_channel(self, configuration: ChannelCreate | dict[str, Any]) -> ChannelConfig:
        try:
            source = configuration.model_dump() if isinstance(configuration, ChannelCreate) else configuration
            data = ChannelCreate.model_validate(source)
        except (ValidationError, ValueError, TypeError):
            raise ModelProviderError("INVALID_CONFIGURATION", "The model channel configuration is invalid.") from None
        _require_trusted_endpoint(data.base_url)
        self.registry.get(data.provider_id)
        now = datetime.now(UTC)
        channel = ChannelConfig(**data.model_dump(), id=str(uuid4()), created_at=now, updated_at=now)
        return self._store(lambda: self.store.create_channel(channel))

    def update_channel(self, channel_id: str, configuration: ChannelUpdate | dict[str, Any]) -> ChannelConfig:
        canonical_id(channel_id)
        try:
            source = configuration.model_dump(exclude_unset=True) if isinstance(configuration, ChannelUpdate) else configuration
            data = ChannelUpdate.model_validate(source)
        except (ValidationError, ValueError, TypeError):
            raise ModelProviderError("INVALID_CONFIGURATION", "The model channel configuration is invalid.") from None
        if data.base_url is not None:
            _require_trusted_endpoint(data.base_url)
        if data.provider_id is not None:
            self.registry.get(data.provider_id)
        return self._store(lambda: self.store.update_channel(channel_id, data.model_dump(exclude_unset=True)))

    @staticmethod
    def _credential_error(operation: str, callback):
        try:
            return callback()
        except ModelProviderError:
            raise
        except Exception:
            raise ModelProviderError(f"CREDENTIAL_{operation}_FAILED", "The secure credential operation could not be completed.") from None

    def _restore(self, reference: str, original: str | None) -> None:
        try:
            if original is None:
                self.credentials.delete(reference)
            else:
                self.credentials.put(reference, original)
        except Exception:
            raise ModelProviderError(
                "CREDENTIAL_COMPENSATION_FAILED",
                "The credential operation failed and its rollback could not be confirmed. Review this channel's credential state before continuing.",
            ) from None

    def set_credential(self, channel_id: str, secret: str, *, expected_endpoint: tuple[str, str] | None = None) -> None:
        validated_secret(secret)
        with self.store.lock:
            channel = self.get_channel(channel_id)
            _require_trusted_endpoint(channel.base_url)
            # A channel may have been edited while the user was entering the key.
            if expected_endpoint is not None and expected_endpoint != (channel.provider_id, channel.base_url):
                raise ModelProviderError("CREDENTIAL_REBIND_BLOCKED", "The channel endpoint changed during credential input.")
            reference = channel.api_key_reference or CREDENTIAL_PREFIX + str(uuid4())
            original = self._credential_error("READ", lambda: self.credentials.get(reference))
            try:
                self._credential_error("WRITE", lambda: self.credentials.put(reference, secret))
                self._store(lambda: self.store.set_key_reference(
                    channel.id, reference, expected_binding=(channel.provider_id, channel.base_url, channel.api_key_reference),
                ))
            except Exception:
                self._restore(reference, original)
                raise

    def delete_credential(self, channel_id: str) -> None:
        with self.store.lock:
            channel = self.get_channel(channel_id)
            if channel.api_key_reference is None:
                return
            reference = channel.api_key_reference
            original = self._credential_error("READ", lambda: self.credentials.get(reference))
            try:
                self._credential_error("DELETE", lambda: self.credentials.delete(reference))
                self._store(lambda: self.store.set_key_reference(
                    channel.id, None, expected_binding=(channel.provider_id, channel.base_url, channel.api_key_reference),
                ))
            except Exception:
                self._restore(reference, original)
                raise

    def delete_channel(self, channel_id: str) -> None:
        canonical_id(channel_id)
        with self.store.lock:
            channel = self._store(lambda: self.store.assert_deletable(channel_id))
            reference = channel.api_key_reference
            original = self._credential_error("READ", lambda: self.credentials.get(reference)) if reference else None
            try:
                if reference:
                    self._credential_error("DELETE", lambda: self.credentials.delete(reference))
                self._store(lambda: self.store.delete_channel(channel_id))
            except Exception:
                if reference:
                    self._restore(reference, original)
                raise

    def credential_status(self, channel_id: str) -> bool:
        channel = self.get_channel(channel_id)
        if channel.api_key_reference is None:
            return False
        return self._credential_error("READ", lambda: self.credentials.exists(channel.api_key_reference))

    def get_routing(self):
        return self._store(self.store.get_routing)

    def set_default(self, channel_id: str | None):
        if channel_id is not None:
            canonical_id(channel_id)
        return self._store(lambda: self.store.assign_route("default", "", channel_id))

    def assign_role(self, role: str, channel_id: str | None):
        if role not in MODEL_ROLES:
            raise ModelProviderError("INVALID_ROLE", "The requested model role is not defined.")
        if channel_id is not None:
            canonical_id(channel_id)
        return self._store(lambda: self.store.assign_route("role", role, channel_id))

    def assign_task_type(self, task_type: str, channel_id: str | None):
        if channel_id is not None:
            canonical_id(channel_id)
        return self._store(lambda: self.store.assign_route("task_type", task_type, channel_id))

    def resolve(self, *, channel_id=None, role=None, task_type=None, required_capabilities=None):
        channel = self._store(lambda: self.router.resolve(channel_id=channel_id, role=role, task_type=task_type, required_capabilities=required_capabilities))
        _require_trusted_endpoint(channel.base_url)
        return channel

    def close(self) -> None:
        self.store.close()
