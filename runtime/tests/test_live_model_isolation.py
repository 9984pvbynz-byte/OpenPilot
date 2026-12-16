"""Offline checks for opt-in model fixtures, including planning cost comparisons."""

from contextlib import closing
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import Mock

import pytest

from openpilot_runtime.model_provider import ModelProviderError, ModelProviderService, ModelStore

CONFIG = dict(provider_id="openai-compatible", model_id="test", base_url="http://127.0.0.1:12345/v1",
              model_capabilities={"text_generation": True, "structured_output": True})


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts" / "fixtures"))
    import live_model

    path = tmp_path / "test profile.sqlite3"
    monkeypatch.setattr(live_model, "default_data_path", lambda: path)
    monkeypatch.setattr(live_model, "WindowsCredentialManager", Mock())
    monkeypatch.setattr(live_model.OpenAICompatibleAdapter, "generate", Mock())
    return live_model, path


def test_missing_profile_is_not_created(local):
    live, path = local
    with pytest.raises(ModelProviderError):
        live.isolated_models(lambda _: None)
    assert not path.exists()


def test_pinned_planning_route_never_falls_back_mid_task(local):
    live, path = local
    with closing(ModelProviderService(ModelStore(path), Mock())) as profile:
        default = profile.create_channel(dict(CONFIG, display_name="Default"))
        planning = profile.create_channel(dict(CONFIG, display_name="Planning"))
        profile.set_default(default.id)
        assert live.configured_channel() == default
        profile.assign_role("planning", planning.id)
        profile.set_credential(planning.id, "fixture")
        planning = profile.get_channel(planning.id)
        service, adapter = live.isolated_models(lambda _: None)
        with closing(service):
            assert service.store.path == ":memory:"
            assert service.resolve(role="planning") == planning
            assert service.list_channels() == [planning]
            profile.assign_role("planning", None)
            with pytest.raises(ModelProviderError, match="changed"):
                service.credentials.get(planning.api_key_reference)
            with pytest.raises(ModelProviderError):
                adapter.generate(planning, Mock(output_schema={"type": "object"}))
            live.WindowsCredentialManager.assert_not_called()
            live.OpenAICompatibleAdapter.generate.assert_not_called()


@pytest.mark.parametrize("per_step", [True, False])
@pytest.mark.parametrize("missing_first", [True, False])
def test_form_costs_require_complete_usage(local, monkeypatch, capsys, per_step, missing_first):
    from test_agent_sequence import decide

    live, path = local
    with closing(ModelProviderService(ModelStore(path), Mock())) as profile:
        channel = profile.create_channel(dict(CONFIG, display_name="Planning"))
        profile.set_default(channel.id)
    generate = live.OpenAICompatibleAdapter.generate
    counters = {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}

    def synthetic(channel, request, credential):
        result = decide(channel, request, credential)
        # The live fixture filters by title, while the unit-test form ignores it.
        return result.model_copy(update={
            "text": result.text.replace('"Fixture"', '"配送表单"'),
            "usage": None if missing_first and generate.call_count == 1 else counters,
        })

    generate.side_effect = synthetic
    script = Path(__file__).resolve().parents[2] / "scripts" / "smoke-agent-live.py"
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "argv", [str(script), *(["--per-step"] if per_step else []), "form"])
    runpy.run_path(str(script), run_name="__main__")
    output = capsys.readouterr().out
    report = json.loads(output.splitlines()[-1])
    expected = 12 if per_step else 1
    assert report["steps"] == 12 and report["writes"] == report["approvals"] == 3
    assert report["model_calls"] == generate.call_count == expected
    assert report["usage_requests"] == expected - int(missing_first)
    assert report["usage"] == (None if missing_first else {k: v * expected for k, v in counters.items()})
    assert "配送表单" not in output and CONFIG["base_url"] not in output
    live.WindowsCredentialManager.assert_not_called()
