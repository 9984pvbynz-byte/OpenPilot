"""Real authenticated HTTP/WS transport; desktop effects use an isolated fixture."""

import json
from pathlib import Path
import sys
import time
from uuid import uuid4

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from openpilot_runtime.agent.native_core import NativeAgentCore
from openpilot_runtime.agent.tools import ToolRegistry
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


@pytest.mark.parametrize("operation", ["compare-values", "read-text", "quote-text"])
def test_manual_request_cannot_supply_its_own_document_sources(runtime, operation):
    left = {"target": TARGET, "control": CONTROL, "title": "A"}
    right = {"target": {**TARGET, "hwnd": 123}, "control": CONTROL, "title": "B"}
    inputs = {
        "compare-values": {"left": left, "right": right},
        "read-text": {"source": left, "start": 0, "digest": None},
        "quote-text": {"sources": [{"source": left, "digest": "a" * 64}], "source_index": 0,
                       "quote_start": 1, "quote": "内容", "answer": "内容"},
    }
    task_id = created(runtime)
    status, body = mutate(runtime, "steps/prepare", task_id=task_id,
                          tool_id=f"desktop.control.{operation}", input=inputs[operation])
    assert status == 403 and body["error"]["code"] == "TOOL_BLOCKED"
    assert post(runtime, "tasks/get", task_id=task_id)[1]["data"]["steps"] == []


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
    ("tasks/create", {"command_id": str(uuid4()), "goal": "x", "metadata": {"agent_mode": "auto"}}),
    ("tasks/create", {"command_id": str(uuid4()), "goal": "x", "mode": "script"}),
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


@pytest.mark.parametrize("options", [
    {"access": "full"},
    {"mode": "auto", "access": "all"},
    {"mode": "auto", "access": True},
    {"mode": "auto", "metadata": {"agent_access": "full"}},
    {"mode": "auto", "metadata": {"planner_model": {}}},
    {"mode": "auto", "planner_model": {"model_id": "other"}},
    {"planner_model": {"channel_id": str(uuid4()), "model_id": "other", "channel_updated_at": "2026-01-01T00:00:00Z"}},
    {"mode": "auto", "planner_model": {"channel_id": str(uuid4()), "model_id": "other",
                                      "channel_updated_at": "2026-01-01T00:00:00Z", "base_url": "https://invalid.example"}},
])
def test_invalid_access_or_planner_options(runtime, options):
    status, body = mutate(runtime, "tasks/create", goal="Invalid options", **options)
    assert status == 422 and body["data"] is None


@pytest.mark.parametrize("access", ["confirm", "full"])
def test_auto_without_route_stops_without_running_a_tool(runtime, access):
    status, body = mutate(runtime, "tasks/create", goal="No model configured", mode="auto", access=access)
    assert status == 200 and body["data"]["task"]["status"] == "PLANNING"
    assert body["data"]["task"]["metadata"].get("agent_access", "confirm") == access
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        _, current = post(runtime, "tasks/get", task_id=body["data"]["task"]["task_id"])
        detail = current["data"]
        if detail["task"]["status"] == "FAILED":
            break
        time.sleep(0.02)
    assert detail["task"]["error"]["code"] == "PLANNER_UNAVAILABLE"
    assert not detail["steps"] and not detail["executions"]


def test_unknown_engine_cannot_be_overridden_by_http(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPILOT_AGENT_CORE", "not-a-library-path")
    with run_runtime(command(tmp_path)) as live:
        assert live.request("/health", live.headers)[0] == 200
        assert post(live, "tasks/list", core="python")[0] == 422
        status, result = post(live, "tasks/list")
        assert status == 503 and result["error"]["code"] == "AGENT_CORE_UNAVAILABLE"
        assert "not-a-library-path" not in json.dumps(result)


@pytest.mark.parametrize("engine", [
    "python", pytest.param("rust", marks=pytest.mark.skipif(
        not NativeAgentCore.available(), reason="Build the Rust Agent Core release library")),
])
def test_full_access_selected_model_end_to_end(tmp_path, monkeypatch, engine):
    from test_model_api import create as create_channel, post as model_post
    from test_openai_compatible import completion, server

    if engine == "python":
        monkeypatch.delenv("OPENPILOT_AGENT_CORE", raising=False)
    else:
        monkeypatch.setenv("OPENPILOT_AGENT_CORE", engine)
    decisions = iter([
        {"tool": "desktop.windows.list"},
        {"tool": "desktop.inspect", "window": "w1"},
        {"tool": "desktop.control.capabilities", "control": "c1"},
        {"tool": "desktop.control.set-value", "control": "c1", "value": "selected"},
    ])

    def respond(handler):
        if handler.command == "GET":
            body = {"object": "list", "data": [{"id": "chosen-model"}]}
        else:
            fields = dict.fromkeys(("title", "window", "control", "value", "verify_control", "verify_property", "expected",
                                    "start", "quote", "answer", "field_plan"))
            body = completion(json.dumps({**fields, **next(decisions, {"tool": "stop"})}))
        raw = json.dumps(body).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    with server(responder=respond) as (url, requests), run_runtime(command(tmp_path)) as live:
        channel = create_channel(live, base_url=url, model_capabilities={"text_generation": True, "structured_output": True})
        selection = {"channel_id": channel["id"], "model_id": "chosen-model", "channel_updated_at": channel["updated_at"]}
        options = {"command_id": str(uuid4()), "mode": "auto", "goal": "selected", "access": "full", "planner_model": selection}
        status, rejected = mutate(live, "tasks/create", **options)
        assert status == 409 and rejected["error"]["code"] == "PLANNER_SELECTION_INVALID"
        assert not requests
        assert model_post(live, "models/list", channel_id=channel["id"])[0] == 200
        status, created = mutate(live, "tasks/create", **options)
        assert status == 200, created
        task = created["data"]["task"]
        assert task["metadata"] == {"agent_mode": "auto", "agent_access": "full", "planner_model": selection}
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            detail = post(live, "tasks/get", task_id=task["task_id"])[1]["data"]
            if detail["task"]["status"] in ("COMPLETED", "FAILED", "UNKNOWN", "AWAITING_CONFIRMATION"):
                break
            time.sleep(0.02)
        assert detail["task"]["status"] == "COMPLETED", detail["task"]
        assert detail["task"]["result"]["evidence"]["observed"] == "selected"
        assert [json.loads(r["body"])["model"] for r in requests if r["method"] == "POST"] == ["chosen-model"] * 4
        assert model_post(live, "channels/update", channel_id=channel["id"], changes={"enabled": False})[0] == 200
        assert mutate(live, "tasks/create", **options)[1]["data"] == created["data"]
        status, rejected = mutate(live, "tasks/create", **{**options, "command_id": str(uuid4())})
        assert status == 409 and rejected["error"]["code"] == "PLANNER_SELECTION_INVALID"
        assert len(requests) == 5
    assert f"Agent decision engine={engine}" in "".join(live.log_lines)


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
    assert status == 200
    assert body["data"]["tools"] == ToolRegistry().list_definitions()
    assert any(t["tool_id"] == "desktop.app.open" and t["risk_level"] == "HIGH" for t in body["data"]["tools"])
    assert {t["risk_level"] for t in body["data"]["tools"]} == {"LOW", "HIGH"}


def test_workspace_step_is_single_use_and_requires_explicit_approval(runtime):
    task_id = created(runtime)
    args = {"destination": "fixture.txt", "text": "verified"}
    status, body = mutate(runtime, "steps/prepare", task_id=task_id, tool_id="fs.write-text", input=args)
    assert status == 200
    step = body["data"]["steps"][0]
    assert body["data"]["authorizations"][0]["status"] == "PENDING"
    command = {"task_id": task_id, "step_id": step["step_id"]}
    assert mutate(runtime, "steps/execute", **command)[0] == 403
    grant(runtime, task_id, step["authorization_id"])
    command_id = str(uuid4())
    status, first = mutate(runtime, "steps/execute", command_id=command_id, **command)
    assert status == 200 and first["data"]["task"]["status"] == "VERIFYING"
    assert first["data"]["executions"][0]["verification_status"] == "UNKNOWN"
    assert mutate(runtime, "steps/execute", command_id=command_id, **command)[1]["data"] == first["data"]
    assert mutate(runtime, "steps/execute", **command)[0] == 409
    status, body = mutate(runtime, "tasks/verify", task_id=task_id)
    result = body["data"]["task"]["result"]
    assert status == 200 and result["verification_status"] == "VERIFIED"
    assert result["evidence"]["observed"] == first["data"]["executions"][0]["output"]


def test_local_auto_goal_needs_no_planning_provider(runtime):
    status, body = mutate(runtime, "tasks/create", mode="auto", goal="文本按行去重：一\n二\n一")
    task = body["data"]["task"]
    deadline = time.monotonic() + 5
    while task["status"] not in ("COMPLETED", "UNKNOWN", "FAILED") and time.monotonic() < deadline:
        time.sleep(0.03)
        status, body = post(runtime, "tasks/get", task_id=task["task_id"])
        task = body["data"]["task"]
    assert status == 200 and task["status"] == "COMPLETED", task
    assert task["result"]["evidence"]["observed"] == {"text": "一\n二"}
    assert [s["tool_id"] for s in body["data"]["steps"]] == ["data.text.deduplicate"]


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
