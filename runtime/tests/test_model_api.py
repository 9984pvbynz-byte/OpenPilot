"""Authenticated real HTTP/WS integration. Fixtures are never live model evidence."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import pytest
from websockets.sync.client import connect

from openpilot_runtime.model_api import SUFFIXES
from openpilot_runtime.model_api import ModelApi
from openpilot_runtime.model_provider import ModelProviderError, ModelProviderService, ModelStore
from test_runtime import RUNTIME_DIR, TIMEOUT, desktop_post, run_runtime

FIXTURE = [sys.executable, "-u", str(RUNTIME_DIR / "tests" / "fixtures" / "model_provider.py")]
PREFIX = "/v1/models/"


def test_api_respects_an_adapter_pre_registered_by_the_runtime_composition_root():
    class Adapter:
        def generate(self, *args):
            raise AssertionError("Registration must not call the network")

        def list_models(self, *args):
            raise AssertionError("Registration must not call the network")

    service = ModelProviderService(ModelStore(":memory:"), object())
    adapter = Adapter()
    service.registry.attach_adapter("openai-compatible", adapter)
    api = ModelApi(service)
    conflicting = ModelApi(service, Adapter())
    try:
        assert api.service().registry.get_adapter("openai-compatible") is adapter
        with pytest.raises(ModelProviderError) as error:
            conflicting.service()
        assert error.value.code == "ADAPTER_ALREADY_REGISTERED"
    finally:
        api.close()
        conflicting.close()


@contextmanager
def model_runtime(marker=None):
    with TemporaryDirectory(prefix="openpilot-model-test-") as directory:
        with run_runtime([*FIXTURE, directory, *([str(marker)] if marker else [])]) as live:
            yield live


@pytest.fixture(scope="module")
def runtime():
    with model_runtime() as live:
        yield live
    assert "fixture-sensitive-key" not in "".join(live.log_lines)
    assert "private upstream" not in "".join(live.log_lines)


def post(runtime, suffix, **fields):
    request_id = str(uuid4())
    status, body = desktop_post(runtime, PREFIX + suffix, {"request_id": request_id, **fields})
    assert body["request_id"] == request_id
    assert set(body) == {"request_id", "status", "data", "error"}
    return status, body


def create(runtime, **changes):
    status, body = post(runtime, "channels/create", **{
        "provider_id": "openai-compatible", "model_id": "fixture-model", "display_name": "Integration fixture",
        "base_url": "http://127.0.0.1:12345/v1", "model_capabilities": {"text_generation": True}, **changes,
    })
    assert status == 200, body
    return body["data"]


@pytest.mark.parametrize("suffix", SUFFIXES)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_every_model_endpoint_requires_authentication_before_body_validation(runtime, suffix, headers):
    status, body = desktop_post(runtime, PREFIX + suffix, "not-json-private-value", headers)
    assert status == 401 and body["error"]["code"] == "UNAUTHORIZED"
    assert body["data"] is None and "private" not in json.dumps(body)


def test_channel_routing_and_write_only_credentials_round_trip(runtime):
    status, body = post(runtime, "providers/list")
    assert status == 200
    providers = {item["id"]: item for item in body["data"]["providers"]}
    assert len(providers) == 5
    assert providers["openai-compatible"]["status"] == "implemented_unverified"
    assert all(item["status"] == "planned" for name, item in providers.items() if name != "openai-compatible")
    channel = create(runtime, display_name="中文配置")
    identifier = channel["id"]
    assert channel["api_key_reference"] is None and channel["model_capabilities"]["source"] == "user"
    assert channel["created_at"] == channel["updated_at"]

    secret = "fixture-sensitive-key-do-not-echo"
    assert post(runtime, "credentials/set", channel_id=identifier, api_key=secret)[0] == 200
    assert post(runtime, "credentials/status", channel_id=identifier)[1]["data"] == {
        "configured": True, "storage": "windows-credential-manager",
    }
    status, listing = post(runtime, "channels/list")
    assert status == 200 and secret not in json.dumps(listing)
    saved = next(item for item in listing["data"]["channels"] if item["id"] == identifier)
    assert saved["api_key_reference"].startswith("openpilot:model-channel:")
    assert post(runtime, "channels/update", channel_id=identifier, changes={"base_url": "https://other.example/v1"})[1]["error"]["code"] == "CREDENTIAL_REBIND_BLOCKED"
    assert post(runtime, "channels/update", channel_id=identifier, changes={"display_name": "已修改"})[1]["data"]["display_name"] == "已修改"
    assert post(runtime, "routing/default", channel_id=identifier)[1]["data"]["default_channel_id"] == identifier
    assert post(runtime, "routing/role", role="planning", channel_id=identifier)[1]["data"]["roles"]["planning"] == identifier
    routes = post(runtime, "routing/task", task_type="document-review", channel_id=identifier)[1]["data"]
    assert routes["task_types"]["document-review"] == identifier
    assert routes["roles"] == {"main": None, "planning": identifier, "execution": None, "verification": None}
    assert post(runtime, "routing/get")[1]["data"] == routes
    assert post(runtime, "channels/delete", channel_id=identifier)[0] == 409

    status, tested = post(runtime, "channels/test", channel_id=identifier)
    assert status == 200 and tested["data"]["verified"] is True
    assert tested["data"]["adapter_status"] == "implemented_unverified"
    assert "text" not in tested["data"]  # Connection evidence is not task success.
    assert post(runtime, "models/list", channel_id=identifier)[1]["data"]["models"][0]["id"] == "fixture-model"
    for suffix, fields in (("routing/default", {}), ("routing/role", {"role": "planning"}), ("routing/task", {"task_type": "document-review"})):
        assert post(runtime, suffix, channel_id=None, **fields)[0] == 200
    assert post(runtime, "credentials/delete", channel_id=identifier)[0] == 200
    assert post(runtime, "credentials/status", channel_id=identifier)[1]["data"]["configured"] is False
    assert post(runtime, "channels/update", channel_id=identifier, changes={"base_url": "https://other.example/v1"})[0] == 200
    assert post(runtime, "channels/delete", channel_id=identifier)[0] == 200
    assert post(runtime, "credentials/status", channel_id=identifier)[0] == 404


@pytest.mark.parametrize("changes,expected", [
    ({"provider_id": "anthropic"}, (501, "PROVIDER_NOT_IMPLEMENTED")),
    ({"enabled": False}, (422, "CHANNEL_DISABLED")),
    ({"model_capabilities": {}}, (422, "MODEL_CAPABILITY_UNAVAILABLE")),
    ({"model_id": "rate-limited-fixture"}, (429, "PROVIDER_RATE_LIMITED")),
    ({"model_id": "timeout-fixture"}, (504, "PROVIDER_TIMEOUT")),
    ({"model_id": "fault-fixture"}, (502, "MODEL_INTERNAL_ERROR")),
    ({"model_id": "empty-fixture"}, (502, "MODEL_RESPONSE_INVALID")),
])
def test_unavailable_and_failed_models_return_explicit_sanitized_errors(runtime, changes, expected):
    channel = create(runtime, **changes)
    status, body = post(runtime, "channels/test", channel_id=channel["id"])
    assert (status, body["error"]["code"]) == expected
    assert body["data"] is None and "private" not in json.dumps(body)
    if status == 429:
        assert body["error"]["retry_after_seconds"] == 7
    assert post(runtime, "channels/delete", channel_id=channel["id"])[0] == 200


@pytest.mark.skipif(sys.platform != "win32", reason="HTTP LAN consent is Windows-only")
def test_lan_endpoint_revocation_blocks_model_probes_without_blocking_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    consent = tmp_path / "OpenPilot" / "trusted-model-http.txt"
    consent.parent.mkdir()
    url = "http://192.168.42.10:8000/v1"
    with model_runtime() as live:
        consent.write_bytes(url.encode("ascii"))
        channel = create(live, base_url=url + "/")
        assert channel["base_url"] == url
        fields = {"channel_id": channel["id"]}
        assert post(live, "credentials/set", **fields, api_key=uuid4().hex)[0] == 200
        assert post(live, "channels/test", **fields)[0] == 200
        consent.unlink()
        for action, extra in (("channels/test", {}), ("models/list", {}), ("credentials/set", {"api_key": uuid4().hex})):
            status, body = post(live, action, **fields, **extra)
            assert (status, body["error"]["code"]) == (422, "INVALID_BASE_URL")
        assert post(live, "channels/list")[1]["data"]["channels"][0]["id"] == channel["id"]
        assert post(live, "credentials/delete", **fields)[0] == 200
        assert post(live, "channels/delete", **fields)[0] == 200


def test_native_prompt_binding_is_checked_before_credential_write(runtime):
    channel = create(runtime)
    identifier = channel["id"]
    binding = {"expected_provider_id": channel["provider_id"], "expected_base_url": channel["base_url"]}
    fields = {"channel_id": identifier, "api_key": "fixture-sensitive-key"}
    assert post(runtime, "credentials/set", **fields, expected_provider_id=channel["provider_id"])[0] == 422
    assert post(runtime, "channels/update", channel_id=identifier, changes={"base_url": "https://other.example/v1"})[0] == 200
    status, body = post(runtime, "credentials/set", **fields, **binding)
    assert status == 409 and body["error"]["code"] == "CREDENTIAL_REBIND_BLOCKED"
    assert post(runtime, "credentials/status", channel_id=identifier)[1]["data"]["configured"] is False
    binding["expected_base_url"] = "https://other.example/v1"
    assert post(runtime, "credentials/set", **fields, **binding)[0] == 200
    assert post(runtime, "credentials/status", channel_id=identifier)[1]["data"]["configured"] is True
    assert post(runtime, "credentials/delete", channel_id=identifier)[0] == 200
    assert post(runtime, "channels/delete", channel_id=identifier)[0] == 200


def test_fixed_probes_are_distinct_and_do_not_change_user_declarations(runtime):
    channel = create(runtime)
    fields = {"channel_id": channel["id"]}
    assert post(runtime, "channels/test", **fields, probe="text")[1]["data"]["probe"] == "text"
    assert post(runtime, "channels/test", **fields, probe="json")[1]["error"]["code"] == "MODEL_CAPABILITY_UNAVAILABLE"
    assert post(runtime, "channels/test", **fields, probe="custom")[0] == 422
    assert post(runtime, "channels/test", **fields, probe="text", messages=[])[0] == 422
    assert post(runtime, "models/list", **fields, probe="json")[0] == 422
    capabilities = {"text_generation": True, "structured_output": True}
    assert post(runtime, "channels/update", **fields, changes={"model_capabilities": capabilities})[0] == 200
    status, body = post(runtime, "channels/test", **fields, probe="json")
    assert status == 200 and body["data"]["verified"] is True and body["data"]["probe"] == "json"
    assert "text" not in body["data"] and "output_schema" not in body["data"]
    assert post(runtime, "channels/delete", **fields)[0] == 200


@pytest.mark.parametrize("case", ["wrong-type", "wrong-value", "extra", "duplicate", "not-an-object", "not-json", "incomplete"])
def test_json_probe_requires_the_exact_result_and_withholds_provider_content(runtime, case):
    channel = create(runtime, model_id=case, model_capabilities={"text_generation": True, "structured_output": True})
    status, body = post(runtime, "channels/test", channel_id=channel["id"], probe="json")
    assert status == 502 and body["error"]["code"] == "MODEL_JSON_INVALID"
    assert body["data"] is None and "private" not in json.dumps(body)
    assert post(runtime, "channels/delete", channel_id=channel["id"])[0] == 200


def test_missing_native_credential_does_not_silently_send_anonymous_request(runtime):
    channel = create(runtime)
    identifier = channel["id"]
    assert post(runtime, "credentials/set", channel_id=identifier, api_key="fixture-missing-credential")[0] == 200
    status, body = post(runtime, "channels/test", channel_id=identifier)
    assert status == 404 and body["error"]["code"] == "CREDENTIAL_NOT_FOUND"
    assert post(runtime, "channels/delete", channel_id=identifier)[0] == 200


@pytest.mark.parametrize("suffix,fields", [
    ("providers/list", {"api_key": "private-unexpected-field"}),
    ("routing/task", {"task_type": "private task", "channel_id": None}),
    ("channels/create", {"provider_id": "openai-compatible", "model_id": "x", "display_name": "x", "base_url": "https://user:private@example.com"}),
    ("channels/create", {"provider_id": "openai-compatible", "model_id": "private\nmodel", "display_name": "x", "base_url": "https://example.com/v1"}),
    ("credentials/set", {"channel_id": str(uuid4()), "api_key": "x" * 2049}),
    ("credentials/set", {"channel_id": str(uuid4()), "api_key": "private\nkey"}),
    ("credentials/set", {"channel_id": str(uuid4()), "api_key": "\ud800"}),
])
def test_validation_never_reflects_private_input(runtime, suffix, fields):
    status, body = post(runtime, suffix, **fields)
    assert status == 422 and body["error"]["code"] == "INVALID_REQUEST"
    assert "private" not in json.dumps(body)


def test_invalid_json_large_requests_and_unexposed_methods(runtime):
    for raw, expected in (("{", (422, "INVALID_REQUEST")), ("x" * 65_537, (413, "PAYLOAD_TOO_LARGE"))):
        status, body = desktop_post(runtime, PREFIX + "providers/list", raw)
        assert (status, body["error"]["code"]) == expected
    assert runtime.request(PREFIX + "providers/list", runtime.headers)[0] == 405
    for suffix in ("credentials/get", "generate"):
        assert desktop_post(runtime, PREFIX + suffix, {"request_id": str(uuid4())})[0] == 404


def test_blocked_model_io_keeps_health_ws_and_uia_available_and_exits_on_parent_eof():
    with model_runtime() as live:
        channel = create(live, model_id="blocked-fixture")
        for _ in range(4):
            status, body = post(live, "channels/test", channel_id=channel["id"], timeout_ms=1000)
            assert status == 504 and body["error"]["code"] == "MODEL_TIMEOUT"
        assert post(live, "providers/list")[1]["error"]["code"] == "MODEL_BUSY"
        assert live.request("/health", live.headers)[0] == 200
        status, body = desktop_post(live, "/v1/desktop/windows/list", {"request_id": str(uuid4())})
        assert status == 200 and body["data"]["windows"] == []
        with connect(live.websocket_url, additional_headers=live.headers, proxy=None, open_timeout=TIMEOUT) as ws:
            assert json.loads(ws.recv(timeout=TIMEOUT))["type"] == "runtime.ready"
            assert live.process.stdin
            live.process.stdin.close()
            assert live.process.wait(timeout=TIMEOUT) == 0


def test_blocked_native_credential_under_store_lock_cannot_delay_parent_eof_exit(tmp_path):
    marker = tmp_path / "native-entered"
    with model_runtime(marker) as live, ThreadPoolExecutor(max_workers=1) as pool:
        channel = create(live)
        pending = pool.submit(post, live, "credentials/set", channel_id=channel["id"], api_key="fixture-block-native-credential")
        deadline = monotonic() + 3
        while not marker.exists() and monotonic() < deadline:
            sleep(0.01)
        assert marker.exists()  # Native operation is holding the store lock.
        assert live.request("/health", live.headers)[0] == 200
        assert not pending.done()
        assert live.process.stdin
        live.process.stdin.close()
        assert live.process.wait(timeout=TIMEOUT) == 0
        try:
            status, body = pending.result(timeout=TIMEOUT)
        except (ConnectionError, OSError):
            pass  # The server may close the HTTP socket before delivering MODEL_STOPPING.
        else:
            assert status == 503 and body["error"]["code"] == "MODEL_STOPPING"
