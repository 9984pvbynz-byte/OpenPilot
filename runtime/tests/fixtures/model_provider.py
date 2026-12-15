"""A real Runtime process with isolated SQLite and test-only model/credential fixtures."""

from contextlib import nullcontext
from pathlib import Path
import sys
from threading import Event

from openpilot_runtime import __main__ as runtime_entry
from openpilot_runtime.app import create_app
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.model_provider import GenerationResult, ModelProviderError, ModelProviderService, ModelStore


class FixtureCredentials:
    def __init__(self):
        self.values = {}

    def get(self, reference):
        value = self.values.get(reference)
        return None if value == "fixture-missing-credential" else value

    def put(self, reference, secret):
        if secret == "fixture-block-native-credential":
            Path(sys.argv[2]).write_text("entered", encoding="utf-8")
            Event().wait()
        self.values[reference] = secret

    def delete(self, reference):
        self.values.pop(reference, None)

    def exists(self, reference):
        return self.get(reference) is not None


class FixtureAdapter:
    def generate(self, channel, request, api_key=None):
        if request.output_schema is not None:
            assert request.output_schema["required"] == ["ok"]
            assert request.output_schema["additionalProperties"] is False
            assert not request.tools
            responses = {
                "wrong-type": '{"ok":1}', "wrong-value": '{"ok":false}',
                "extra": '{"ok":true,"private":"withheld"}', "duplicate": '{"ok":false,"ok":true}',
                "not-an-object": '[["ok",true]]', "not-json": "private text",
            }
            return GenerationResult(
                text=responses.get(channel.model_id, '{"ok": true}'),
                finish_reason="length" if channel.model_id == "incomplete" else "stop",
            )
        if channel.model_id == "blocked-fixture":
            Event().wait()
        if channel.model_id == "rate-limited-fixture":
            raise ModelProviderError("PROVIDER_RATE_LIMITED", "private upstream detail", 7)
        if channel.model_id == "fault-fixture":
            raise RuntimeError("private upstream detail " + (api_key or ""))
        if channel.model_id == "timeout-fixture":
            raise ModelProviderError("PROVIDER_TIMEOUT", "private upstream detail")
        return GenerationResult(text="" if channel.model_id == "empty-fixture" else "OK", usage={"total_tokens": 3})

    def list_models(self, channel, api_key=None, timeout_ms=30_000):
        return [{"id": "fixture-model", "display_name": "Transport fixture"}]


class FixtureDesktop:
    def list_windows(self, title, max_windows):
        return {"windows": [], "truncated": False}


if __name__ == "__main__":
    # The parent removes files after this process exits, including blocked daemon I/O.
    service = ModelProviderService(ModelStore(Path(sys.argv[1]) / "models.sqlite3"), FixtureCredentials())
    runtime_entry.create_app = lambda token: create_app(
        token, model_service=service, model_adapter=FixtureAdapter(),
        desktop_worker=DesktopWorker(lambda: nullcontext(FixtureDesktop())),
    )
    raise SystemExit(runtime_entry.main())
