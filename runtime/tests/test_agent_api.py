"""Real authenticated HTTP/WS transport; desktop effects use an isolated fixture."""

import json
from pathlib import Path
import sys
import time
from uuid import uuid4

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from openpilot_runtime.agent_api import SUFFIXES
from test_runtime import RUNTIME_DIR, desktop_post, run_runtime

TARGET = {"hwnd": 9, "pid": 20}
CONTROL = {"runtime_id": [42, 1]}


def command(directory):
    return [sys.executable, "-u", str(RUNTIME_DIR / "tests/fixtures/agent_runtime.py"), str(directory)]


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    with run_runtime(command(tmp_path_factory.mktemp("agent-http"))) as live:
        yield live
    assert "private-fixture-detail" not in "".join(live.log_lines)


def post(runtime, suffix, **fields):
    request_id = str(uuid4())
    status, body = desktop_post(runtime, "/v1/agent/" + suffix, {"request_id": request_id, **fields})
    assert body["request_id"] == request_id
    assert set(body) == {"request_id", "status", "data", "error"}
    return status, body


def mutate(runtime, suffix, **fields):
    fields.setdefault("command_id", str(uuid4()))
    return post(runtime, suffix, **fields)


def created(runtime, goal="Explicit fixture acceptance"):
    status, body = mutate(runtime, "tasks/create", goal=goal)
    assert status == 200, body
    return body["data"]["task"]["task_id"]


def prepared(runtime, value="verified", timeout_ms=1000):
    task_id = created(runtime)
    status, body = mutate(runtime, "steps/prepare", task_id=task_id,
        tool_id="desktop.control.set-value", input={"target": TARGET, "control": CONTROL, "value": value, "timeout_ms": timeout_ms})
    assert status == 200, body
    return task_id, body["data"]["steps"][-1]["step_id"], body["data"]["authorizations"][-1]["authorization_id"]


def grant(runtime, task_id, authorization_id):
    status, body = mutate(runtime, "authorizations/decide", task_id=task_id, authorization_id=authorization_id, decision="grant")
    assert status == 200, body


@pytest.mark.parametrize("suffix", SUFFIXES)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_agent_bearer_boundary_before_parsing(runtime, suffix, headers):
    status, body = desktop_post(runtime, "/v1/agent/" + suffix, "private-invalid-json", headers)
    assert status == 401 and body["error"]["code"] == "UNAUTHORIZED"
    assert "private" not in json.dumps(body)


@pytest.mark.parametrize("suffix,fields", [
    ("tasks/create", {"command_id": str(uuid4()), "goal": " "}),
    ("tasks/create", {"command_id": str(uuid4()), "goal": "x", "status": "COMPLETED"}),
    ("tasks/list", {"limit": True}), ("tasks/list", {"limit": 101}),
    ("tasks/events", {"task_id": str(uuid4()), "after_sequence": -1}),
    ("authorizations/decide", {"task_id": str(uuid4()), "authorization_id": str(uuid4()), "command_id": str(uuid4()), "decision": "all"}),
    ("steps/execute", {"task_id": str(uuid4()), "step_id": str(uuid4()), "command_id": "guess"}),
    ("steps/prepare", {"task_id": str(uuid4()), "command_id": str(uuid4()), "tool_id": "os.system", "input": {}}),
])
def test_agent_rejects_invalid_and_renderer_state_mutation(runtime, suffix, fields):
    status, body = post(runtime, suffix, **fields)
    assert status in (404, 422), body
    assert body["status"] == "error" and body["data"] is None


def test_create_query_ordered_events_and_durable_command_id(runtime):
    cid = str(uuid4())
    status, body = mutate(runtime, "tasks/create", command_id=cid, goal="持久化真实任务")
    assert status == 200 and body["data"]["task"]["status"] == "CREATED"
    task = body["data"]["task"]
    assert mutate(runtime, "tasks/create", command_id=cid, goal="持久化真实任务")[1]["data"] == body["data"]
    assert mutate(runtime, "tasks/create", command_id=cid, goal="different")[0] == 409
    assert post(runtime, "tasks/get", task_id=task["task_id"])[1]["data"] == body["data"]
    assert task in post(runtime, "tasks/list")[1]["data"]["tasks"]
    events = post(runtime, "tasks/events", task_id=task["task_id"])[1]["data"]["events"]
    assert [e["sequence"] for e in events] == [1]
    assert events[0]["type"] == "task.created" and task["last_sequence"] == 1


def test_exact_authorization_execute_then_independent_verification(runtime):
    task_id, step_id, aid = prepared(runtime)
    status, body = mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)
    assert status == 403 and body["error"]["code"] == "AUTHORIZATION_REQUIRED"
    other = created(runtime)
    assert mutate(runtime, "authorizations/decide", task_id=other, authorization_id=aid, decision="grant")[0] == 403
    grant(runtime, task_id, aid)
    cid = str(uuid4())
    status, body = mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id, command_id=cid)
    assert status == 200, body
    assert body["data"]["task"]["status"] == "VERIFYING"
    assert body["data"]["task"]["result"] is None
    assert body["data"]["executions"][-1]["verification_status"] == "VERIFIED"
    assert body["data"]["authorizations"][-1]["status"] == "CONSUMED"
    assert mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id, command_id=cid)[1]["data"] == body["data"]
    assert mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)[0] == 409
    status, final = mutate(runtime, "tasks/verify", task_id=task_id)
    assert status == 200 and final["data"]["task"]["status"] == "COMPLETED", final
    assert final["data"]["task"]["result"]["verification_status"] == "VERIFIED"
    assert final["data"]["task"]["result"]["evidence"]
    events = post(runtime, "tasks/events", task_id=task_id)[1]["data"]["events"]
    assert [e["sequence"] for e in events] == list(range(1, len(events)+1))
    assert events[-1]["sequence"] == final["data"]["task"]["last_sequence"]
    assert {"authorization.required", "authorization.granted", "tool.execution.started", "tool.execution.completed", "verification.started", "verification.completed", "task.completed"} <= {e["type"] for e in events}


def test_denial_pause_resume_and_cancel_enforced(runtime):
    task_id, step_id, aid = prepared(runtime)
    assert mutate(runtime, "authorizations/decide", task_id=task_id, authorization_id=aid, decision="deny")[0] == 200
    assert mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)[0] == 403
    assert mutate(runtime, "tasks/pause", task_id=task_id)[1]["data"]["task"]["status"] == "PAUSED"
    assert mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)[0] == 409
    assert mutate(runtime, "tasks/resume", task_id=task_id)[1]["data"]["task"]["status"] == "AWAITING_CONFIRMATION"
    assert mutate(runtime, "tasks/cancel", task_id=task_id)[1]["data"]["task"]["status"] == "CANCELLED"
    assert mutate(runtime, "steps/execute", task_id=task_id, step_id=step_id)[0] == 409
    assert mutate(runtime, "tasks/resume", task_id=task_id)[0] == 409


def test_websocket_live_order_disconnect_and_replay(runtime):
    task_id = created(runtime)
    with connect(runtime.websocket_url, additional_headers=runtime.headers, proxy=None) as ws:
        assert json.loads(ws.recv(timeout=5))["type"] == "runtime.ready"
        ws.send(json.dumps({"type": "task.subscribe", "task_id": task_id, "after_sequence": 0}))
        initial = json.loads(ws.recv(timeout=5))
        assert initial["type"] == "task.event" and initial["event"]["sequence"] == 1
        mutate(runtime, "tasks/pause", task_id=task_id)
        next_event = json.loads(ws.recv(timeout=5))["event"]
        assert next_event["sequence"] == 2
    mutate(runtime, "tasks/resume", task_id=task_id)
    expected = post(runtime, "tasks/events", task_id=task_id, after_sequence=2)[1]["data"]["events"]
    with connect(runtime.websocket_url, additional_headers=runtime.headers, proxy=None) as ws:
        ws.recv(timeout=5)
        ws.send(json.dumps({"type": "task.subscribe", "task_id": task_id, "after_sequence": 2}))
        assert [json.loads(ws.recv(timeout=5))["event"] for _ in expected] == expected
        ws.send(json.dumps({"type": "task.created", "task_id": task_id, "sequence": 999}))
        with pytest.raises(ConnectionClosed) as closed:
            ws.recv(timeout=5)
        assert closed.value.rcvd.code == 1008


def test_restart_and_second_runtime_do_not_steal_owner_or_replay(tmp_path):
    with run_runtime(command(tmp_path)) as owner:
        task_id, step_id, aid = prepared(owner)
        grant(owner, task_id, aid)
        with run_runtime(command(tmp_path)) as observer:
            assert post(observer, "tasks/get", task_id=task_id)[1]["data"]["task"]["status"] == "AWAITING_CONFIRMATION"
            status, body = mutate(observer, "steps/execute", task_id=task_id, step_id=step_id)
            assert status == 503 and body["error"]["code"] == "EXECUTION_OWNER_UNAVAILABLE"
        assert post(owner, "tasks/get", task_id=task_id)[1]["data"]["task"]["status"] == "AWAITING_CONFIRMATION"
    with run_runtime(command(tmp_path)) as restarted:
        detail = post(restarted, "tasks/get", task_id=task_id)[1]["data"]
        assert detail["task"]["status"] == "UNKNOWN" and detail["task"]["recovery_required"]
        assert detail["executions"] == [] and detail["authorizations"][-1]["status"] == "REVOKED"
        assert mutate(restarted, "steps/execute", task_id=task_id, step_id=step_id)[0] == 409
        assert mutate(restarted, "tasks/resume", task_id=task_id)[0] == 409


def test_blocked_native_timeout_keeps_unknown_busy_and_runtime_responsive(tmp_path):
    with run_runtime(command(tmp_path)) as live:
        task_id, step_id, aid = prepared(live, "block", 50)
        grant(live, task_id, aid)
        status, body = mutate(live, "steps/execute", task_id=task_id, step_id=step_id)
        assert status == 200 and body["data"]["task"]["status"] == "UNKNOWN", body
        assert body["data"]["executions"][-1]["work_may_continue"]
        assert mutate(live, "tasks/resume", task_id=task_id)[0] == 409
        assert mutate(live, "steps/execute", task_id=task_id, step_id=step_id)[0] == 409
        assert mutate(live, "tasks/cancel", task_id=task_id)[1]["data"]["task"]["status"] == "UNKNOWN"
        assert mutate(live, "tasks/recover", task_id=task_id)[0] == 409
        status, caps = desktop_post(live, "/v1/desktop/control/capabilities", {"request_id": str(uuid4()), "target": TARGET, "control": CONTROL})
        assert status == 503 and caps["error"]["code"] == "UIA_BUSY"
        assert live.request("/health", live.headers)[0] == 200


def test_payload_limit_and_no_generic_execution_surface(runtime):
    assert desktop_post(runtime, "/v1/agent/tasks/create", "x" * 65_537)[0] == 413
    assert desktop_post(runtime, "/v1/agent/events/publish", {"request_id": str(uuid4())})[0] == 404
    status, body = post(runtime, "tools/list")
    assert status == 200 and len(body["data"]["tools"]) == 5
    assert {t["risk_level"] for t in body["data"]["tools"]} == {"LOW", "HIGH"}


@pytest.mark.parametrize("invalid", [
    {"type": "task.subscribe", "after_sequence": 2},
    {"type": "task.subscribe", "after_sequence": True},
    {"type": "task.subscribe", "after_sequence": 0, "source": "renderer"},
    {"type": "task.status.changed", "status": "COMPLETED"},
])
def test_websocket_rejects_invalid_cursor_and_renderer_event_injection(runtime, invalid):
    task_id = created(runtime)
    before = post(runtime, "tasks/get", task_id=task_id)[1]["data"]
    with connect(runtime.websocket_url, additional_headers=runtime.headers, proxy=None) as ws:
        assert json.loads(ws.recv(timeout=5))["type"] == "runtime.ready"
        ws.send(json.dumps({"task_id": task_id, **invalid}))
        with pytest.raises(ConnectionClosed) as closed:
            ws.recv(timeout=5)
        assert closed.value.rcvd.code == 1008
    assert post(runtime, "tasks/get", task_id=task_id)[1]["data"] == before


def test_websocket_binary_frame_is_an_explicit_protocol_rejection(runtime):
    with connect(runtime.websocket_url, additional_headers=runtime.headers, proxy=None) as ws:
        assert json.loads(ws.recv(timeout=5))["type"] == "runtime.ready"
        ws.send(b'{"type":"task.created"}')
        with pytest.raises(ConnectionClosed) as closed:
            ws.recv(timeout=5)
        assert closed.value.rcvd.code == 1008


def test_unsubscribe_does_not_leak_events_from_old_task(runtime):
    first, second = created(runtime), created(runtime)
    with connect(runtime.websocket_url, additional_headers=runtime.headers, proxy=None) as ws:
        ws.recv(timeout=5)
        ws.send(json.dumps({"type": "task.subscribe", "task_id": first, "after_sequence": 0}))
        assert json.loads(ws.recv(timeout=5))["event"]["task_id"] == first
        ws.send(json.dumps({"type": "task.unsubscribe", "task_id": first}))
        ws.send(json.dumps({"type": "task.subscribe", "task_id": second, "after_sequence": 0}))
        # The second subscription is a protocol barrier after unsubscribe.
        assert json.loads(ws.recv(timeout=5))["event"]["task_id"] == second
        mutate(runtime, "tasks/pause", task_id=first)
        mutate(runtime, "tasks/pause", task_id=second)
        event = json.loads(ws.recv(timeout=5))["event"]
        assert event["task_id"] == second and event["sequence"] == 2


def test_shared_credential_lock_does_not_block_agent_event_loop_or_eof(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from test_model_api import create as create_channel, model_runtime, post as model_post
    marker, started = tmp_path / "native-entered", Event()
    with model_runtime(marker) as live, ThreadPoolExecutor(max_workers=2) as pool:
        channel = create_channel(live)
        credential = pool.submit(model_post, live, "credentials/set", channel_id=channel["id"], api_key="fixture-block-native-credential")
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            started.wait(0.01)
        assert marker.exists()
        def blocked_agent():
            started.set()
            return mutate(live, "tasks/create", goal="Agent storage waits off the event loop")
        agent = pool.submit(blocked_agent)
        assert started.wait(2) and not agent.done()
        assert live.request("/health", live.headers)[0] == 200
        with connect(live.websocket_url, additional_headers=live.headers, proxy=None) as ws:
            assert json.loads(ws.recv(timeout=5))["type"] == "runtime.ready"
            status, body = desktop_post(live, "/v1/desktop/windows/list", {"request_id": str(uuid4())})
            assert status == 200 and body["data"]["windows"] == []
            live.process.stdin.close()
            assert live.process.wait(timeout=10) == 0
        for pending in (credential, agent):
            try:
                status, body = pending.result(timeout=10)
            except (ConnectionError, OSError):
                pass
            else:
                assert status == 503 and body["error"]["code"] in ("MODEL_STOPPING", "AGENT_STOPPING")
