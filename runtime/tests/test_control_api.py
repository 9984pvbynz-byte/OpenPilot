"""Exercise control contracts against real authenticated Runtime subprocesses."""

import sys
from uuid import uuid4

import pytest

from test_runtime import RUNTIME_DIR, desktop_post, run_runtime
from test_agent_api import command, created, grant, mutate, prepared


CAPABILITIES = "/v1/desktop/control/capabilities"
INVOKE = "/v1/desktop/control/invoke"
SET_VALUE = "/v1/desktop/control/set-value"
TARGET = {"hwnd": 9, "pid": 20}
CONTROL = {"runtime_id": [42, 1]}


def request(**extra):
    return {"request_id": str(uuid4()), "target": TARGET, "control": CONTROL, **extra}


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    with run_runtime(command(tmp_path_factory.mktemp("control-http"))) as live:
        yield live


@pytest.mark.parametrize("path", [CAPABILITIES, INVOKE, SET_VALUE])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_control_endpoints_require_bearer_before_reading_request(runtime, path, headers):
    status, body = desktop_post(runtime, path, "invalid json", headers)
    assert status == 401 and body["error"]["code"] == "UNAUTHORIZED"
    assert body["status"] == "error" and body["data"] is None
    if path != CAPABILITIES:
        assert body["error"]["verification_status"] == "FAILED"


@pytest.mark.parametrize(("path", "changes"), [
    (CAPABILITIES, {"target": {"title": "Do not guess a mutable title"}}),
    (CAPABILITIES, {"target": {"hwnd": 9}}),
    (CAPABILITIES, {"control": {"runtime_id": []}}),
    (CAPABILITIES, {"control": {"runtime_id": [1] * 33}}),
    (CAPABILITIES, {"control": {"runtime_id": [True]}}),
    (CAPABILITIES, {"control": {"runtime_id": [2**31]}}),
    (CAPABILITIES, {"control": {"runtime_id": [1], "name": "Guessed target"}}),
    (SET_VALUE, {"value": "x" * 1025}),
    (SET_VALUE, {"value": "before\0after"}),
    (SET_VALUE, {"value": "\ud800"}),
    (SET_VALUE, {"value": "normal", "timeout_ms": "500"}),
    (INVOKE, {"verification": {"control": CONTROL, "property": "is_enabled", "expected": "true"}}),
    (INVOKE, {"verification": {"control": CONTROL, "property": "value", "expected": True}}),
    (INVOKE, {"verification": {"control": CONTROL, "property": "toggle_state", "expected": "Banana"}}),
    (INVOKE, {"verification": {"control": CONTROL, "property": "expand_collapse_state", "expected": "Unknown"}}),
    (INVOKE, {"function": "os.system"}),
])
def test_control_contract_rejects_invalid_or_unsafe_parameters(runtime, path, changes):
    arguments = request(**changes)
    status, body = desktop_post(runtime, path, arguments)
    assert status == 422 and body["request_id"] == arguments["request_id"]
    assert body["error"]["code"] == "INVALID_REQUEST"
    if path != CAPABILITIES:
        assert body["error"]["verification_status"] == "FAILED"


def test_control_payload_limit_accepts_1024_escaped_astral_characters_but_refuses_oversize(runtime):
    arguments = request(value="😀" * 1024)
    status, body = desktop_post(runtime, SET_VALUE, arguments)
    assert status == 403 and body["error"]["code"] == "AUTHORIZATION_REQUIRED"
    task_id, step_id, aid = prepared(runtime, arguments["value"])
    grant(runtime, task_id, aid)
    status, body = mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)
    assert status == 200 and body["data"]["executions"][-1]["verification_status"] == "VERIFIED"
    assert body["data"]["executions"][-1]["output"]["observed"]["value"] == arguments["value"]
    status, body = desktop_post(runtime, SET_VALUE, "x" * 16385)
    assert status == 413 and body["error"]["verification_status"] == "FAILED"


def test_unknown_response_and_duplicate_are_not_automatically_retried(runtime):
    before = desktop_post(runtime, CAPABILITIES, request())[1]["data"]["control"]["name"]
    task_id, step_id, aid = prepared(runtime, "unknown")
    grant(runtime, task_id, aid)
    command_id = str(uuid4())
    status, body = mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id, command_id=command_id)
    assert status == 200 and body["data"]["task"]["status"] == "UNKNOWN"
    assert mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id, command_id=command_id)[1]["data"] == body["data"]
    assert mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)[0] == 409
    after = desktop_post(runtime, CAPABILITIES, request())[1]["data"]["control"]["name"]
    assert int(after) == int(before) + 1


def test_preflight_failure_and_unexpected_provider_exception_are_distinct(runtime):
    task_id, step_id, aid = prepared(runtime, "reject")
    grant(runtime, task_id, aid)
    status, body = mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)
    execution = body["data"]["executions"][-1]
    assert status == 200 and execution["verification_status"] == "FAILED"
    assert execution["work_may_continue"] is False and execution["executed"] is False
    task_id, step_id, aid = prepared(runtime, "fault")
    grant(runtime, task_id, aid)
    status, body = mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)
    assert status == 200 and body["data"]["executions"][-1]["verification_status"] == "UNKNOWN"
    assert "private-fixture-detail" not in str(body)
    assert desktop_post(runtime, CAPABILITIES, request())[0] == 200


def test_invoke_without_verification_remains_unknown(runtime):
    task_id = created(runtime)
    status, body = mutate(runtime, "steps/prepare", task_id=task_id, tool_id="desktop.control.invoke", input={"target": TARGET, "control": CONTROL})
    assert status == 200, body
    grant(runtime, task_id, body["data"]["authorizations"][-1]["authorization_id"])
    status, body = mutate(runtime, "steps/execute", task_id=task_id, step_id=body["data"]["steps"][-1]["step_id"])
    assert status == 200 and body["data"]["executions"][-1]["verification_status"] == "UNKNOWN"
    assert body["data"]["executions"][-1]["executed"] is True


def test_action_timeout_preserves_worker_slot_unknown_and_safe_runtime_exit(tmp_path):
    with run_runtime(command(tmp_path)) as live:
        task_id, step_id, aid = prepared(live, "block", 50)
        grant(live, task_id, aid)
        status, body = mutate(live, "steps/execute", task_id=task_id, step_id=step_id)
        execution = body["data"]["executions"][-1]
        assert status == 200 and execution["error"]["code"] == "UIA_TIMEOUT"
        assert execution["verification_status"] == "UNKNOWN" and execution["work_may_continue"] is True
        assert mutate(live, "steps/execute", task_id=task_id, step_id=step_id)[0] == 409
        status, body = desktop_post(live, SET_VALUE, request(value="do not queue"))
        assert status == 403 and body["error"]["code"] == "AUTHORIZATION_REQUIRED"
        assert desktop_post(live, CAPABILITIES, request())[1]["error"]["code"] == "UIA_BUSY"
        assert live.request("/health", live.headers) == (200, {"status": "ok", "protocolVersion": 1})
        assert live.process.stdin
        live.process.stdin.close()
        assert live.process.wait(timeout=5) == 0
        with pytest.raises(OSError):
            live.request("/health", live.headers)
