"""Exercise the real controller, SQLite, registry and desktop worker on a synthetic desktop."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
import json
from threading import Event
import time
from uuid import uuid4

import pytest

from fixtures.agent_runtime import Desktop
from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import CAPABILITIES, COMPARE, INSPECT, INVOKE, LIST, SET_VALUE
from openpilot_runtime.desktop_activity import DesktopActivity, InputSample, QUIET_MS
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.model_provider.storage import ModelStore
from openpilot_runtime.text_comparison import compare_texts

TARGET = {"hwnd": 9, "pid": 20}
CONTROL = {"runtime_id": [42, 1]}


def uid():
    return str(uuid4())


def wait_for(controller, task_id, status):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        detail = controller.get_task(task_id)
        if detail["task"]["status"] == status:
            return detail
        time.sleep(0.01)
    pytest.fail(f"Expected {status}, got {detail['task']}")


def plan(detail):
    return [
        (LIST, {}),
        (INSPECT, {"target": TARGET}),
        (CAPABILITIES, {"target": TARGET, "control": CONTROL}),
        (SET_VALUE, {"target": TARGET, "control": CONTROL, "value": detail["task"]["goal"], "timeout_ms": 100}),
    ][len(detail["steps"])]


@pytest.fixture
def auto(tmp_path):
    db = ModelStore(tmp_path / "loop.sqlite3")
    backend = Desktop()
    worker = DesktopWorker(lambda: nullcontext(backend))
    controller = ExecutionController(AgentStore(db), ToolExecutor(worker), planner=plan)
    yield controller, backend
    controller.close()
    worker.close()
    db.close()


def start(controller, goal="expected"):
    return controller.create_task(uid(), goal, mode="auto")["task"]["task_id"]


@pytest.mark.parametrize("scenario", ["same", "changed", "late", "forged"])
def test_two_document_comparison_requires_two_stable_reads(auto, scenario):
    ctl, desktop = auto
    ctl.activity = DesktopActivity(sample=lambda: pytest.fail("A read-only task must not sample input"))
    sources = [{"target": {"hwnd": hwnd, "pid": 20}, "control": CONTROL, "title": str(hwnd)} for hwnd in (8, 9)]
    windows = {s["target"]["hwnd"]: {**desktop.window(), **s["target"], "title": s["title"]} for s in sources}
    inspect, capabilities = desktop.inspect, desktop.capabilities
    desktop.list_windows = lambda **kw: {"windows": list(windows.values()), "truncated": False}
    desktop.inspect = lambda target, **kw: {**inspect(target, **kw), "window": windows[target["hwnd"]]}
    desktop.capabilities = lambda target, **kw: {**capabilities(target, **kw), "window": windows[target["hwnd"]],
                                                "current_value": "甲" * 1024, "value_truncated": True}
    reads = []
    release = Event()

    def compare(left, right):
        reads.append((left, right))
        if len(reads) == 2 and scenario == "late":
            release.wait(4)
        # Both inputs change at the same place outside the excerpt: only the digests differ.
        text = ("乙" if scenario == "changed" and len(reads) > 1 else "甲") + "文" * 6000
        return compare_texts(left["title"], text, right["title"], text)

    desktop.compare_values = compare
    steps = [(LIST, {})]
    for source in sources:
        steps.extend([(INSPECT, {"target": source["target"]}),
                      (CAPABILITIES, {"target": source["target"], "control": CONTROL})])
    inputs = {"left": sources[0], "right": sources[1], "timeout_ms": 100 if scenario == "late" else 4000}
    if scenario == "forged":
        inputs["right"] = {**sources[1], "control": {"runtime_id": [101]}}
    steps.append((COMPARE, inputs))
    ctl.loop.planner = lambda detail: steps[len(detail["steps"])]
    tid = start(ctl, "两个窗口正文相同吗？")
    try:
        state = {"same": "COMPLETED", "forged": "FAILED"}.get(scenario, "UNKNOWN")
        detail = wait_for(ctl, tid, state)
    finally:
        release.set()
    assert not desktop.calls and all(a["risk_level"] == "LOW" for a in detail["authorizations"])
    if scenario == "forged":
        assert not reads
        return
    assert reads == [(sources[0], sources[1])] * 2
    assert "文" * 100 not in json.dumps(detail, ensure_ascii=False)
    if scenario == "same":
        evidence = detail["task"]["result"]["evidence"]
        assert evidence["observed"]["equal"] and "digests" not in evidence["observed"]
    elif scenario == "changed":
        assert detail["task"]["error"]["code"] == "COMPARISON_CHANGED"
    else:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            task = ctl.get_task(tid)["task"]
            if "late_verification" in task["result"]:
                break
            time.sleep(0.01)
        assert task["result"]["late_verification"]["verification_status"] == "VERIFIED"
        assert task["status"] == "UNKNOWN" and task["recovery_required"]
        assert ctl.recover_task(uid(), tid)["task"]["status"] == "COMPLETED"
        assert len(reads) == 3


def test_loop_waits_for_exact_grant_and_reads_back_only_once(auto):
    ctl, desktop = auto
    cid = uid()
    created = ctl.create_task(cid, "expected", mode="auto")
    tid = created["task"]["task_id"]
    pending = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
    assert [e["tool_id"] for e in pending["executions"]] == [LIST, INSPECT, CAPABILITIES]
    assert desktop.calls == 0
    assert ctl.create_task(cid, "expected", mode="auto") == created
    step = pending["steps"][-1]
    for submit in (
        lambda: ctl.execute_step(uid(), tid, step["step_id"]),
        lambda: ctl.prepare_step(uid(), tid, LIST, {}),
        lambda: ctl.verify_task(uid(), tid),
    ):
        with pytest.raises(AgentError) as error:
            submit()
        assert error.value.code == "AUTO_TASK_MANAGED"
    grant = uid(), tid, step["authorization_id"], "grant"
    granted = ctl.decide_authorization(*grant)
    assert ctl.decide_authorization(*grant) == granted
    detail = wait_for(ctl, tid, "COMPLETED")
    assert desktop.calls == 1
    assert detail["task"]["result"]["mode"] == "auto_step_condition"
    assert detail["task"]["result"]["evidence"] == {**step["verification"], "fresh": True, "observed": "expected"}
    events = ctl.list_events(tid)
    assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
    assert len([e for e in events if e["type"] == "agent.planning.started"]) == 4
    assert len([e for e in events if e["type"] == "verification.completed"]) == 1


def test_full_access_is_a_task_scoped_single_write_with_independent_readback(auto):
    ctl, desktop = auto
    cid = uid()
    created = ctl.create_task(cid, "expected", mode="auto", access="full")
    tid = created["task"]["task_id"]
    detail = wait_for(ctl, tid, "COMPLETED")
    assert detail["task"]["metadata"]["agent_access"] == "full"
    assert detail["task"]["result"]["evidence"]["observed"] == "expected"
    assert detail["task"]["result"]["evidence"]["fresh"] is True
    step, grant = detail["steps"][-1], detail["authorizations"][-1]
    assert grant["status"] == "CONSUMED" and grant["risk_level"] == "HIGH"
    assert grant["granted_scope"] == grant["requested_scope"] == {
        key: step[key] for key in ("task_id", "step_id", "tool_id", "input", "verification")
    }
    events = ctl.list_events(tid)
    assert events[0]["data"]["access"] == "full"
    assert not any(e["data"].get("status") == "AWAITING_CONFIRMATION" for e in events)
    policies = [e["data"]["policy"] for e in events if e["type"] == "authorization.granted"]
    assert policies == ["read_only_single_use"] * 3 + ["task_full_access"]
    assert ctl.create_task(cid, "expected", mode="auto", access="full") == created
    with pytest.raises(AgentError) as caught:
        ctl.create_task(cid, "expected", mode="auto", access="confirm")
    assert caught.value.code == "COMMAND_CONFLICT"
    pending = wait_for(ctl, start(ctl, "different"), "AWAITING_CONFIRMATION")
    assert pending["authorizations"][-1]["status"] == "PENDING"
    assert desktop.calls == 1


@pytest.mark.parametrize("access,reason,after", [
    ("confirm", "DESKTOP_IN_USE", "continue"),
    ("full", "DESKTOP_INPUT_UNAVAILABLE", "continue"),
    ("full", "DESKTOP_IN_USE", "edited"),
    ("confirm", "DESKTOP_INPUT_UNAVAILABLE", "expire"),
    ("full", "DESKTOP_IN_USE", "cancel"),
])
def test_desktop_pause_keeps_an_unsubmitted_write_until_explicit_resume(auto, access, reason, after):
    ctl, desktop = auto
    samples = iter([InputSample(12, 0), InputSample(13, 0)] if reason == "DESKTOP_IN_USE" else [None, None])
    ctl.activity = DesktopActivity(sample=lambda: next(samples), wait=lambda _: None)
    tid = ctl.create_task(uid(), "expected", mode="auto", access=access)["task"]["task_id"]
    if access == "confirm":
        pending = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
        ctl.decide_authorization(uid(), tid, pending["steps"][-1]["authorization_id"], "grant")
    paused = wait_for(ctl, tid, "PAUSED")
    step, grant = paused["steps"][-1], paused["authorizations"][-1]
    assert paused["task"]["error"]["code"] == reason and paused["task"]["pause_requested"]
    assert step["status"] == "PREPARED" and step["execution_id"] is None
    assert grant["status"] == "GRANTED" and not desktop.calls
    assert [e["tool_id"] for e in paused["executions"]] == [LIST, INSPECT, CAPABILITIES]
    if after in ("expire", "cancel"):
        if after == "expire":
            with ctl.store.transaction() as db:
                grant["expires_at"] = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
                ctl.store.save(db, "authorizations", grant)
        else:
            ctl.cancel_task(uid(), tid)
        final = ctl.get_task(tid)
        assert final["task"]["status"] == "CANCELLED" and not desktop.calls
        assert final["authorizations"][-1]["status"] == ("EXPIRED" if after == "expire" else "REVOKED")
        return

    if after == "edited":
        desktop.value = "edited while paused"
    # A single resume click followed by no further activity can settle.
    clicks = iter([InputSample(24, 0), InputSample(24, QUIET_MS)])
    ctl.activity = DesktopActivity(sample=lambda: next(clicks), wait=lambda _: None)
    resumed = ctl.resume_task(uid(), tid)
    assert resumed["task"]["error"] is None and not resumed["task"]["pause_requested"]
    final = wait_for(ctl, tid, "FAILED" if after == "edited" else "COMPLETED")
    assert final["authorizations"][-1]["status"] == "CONSUMED"
    assert [e["step_id"] for e in final["executions"] if e["tool_id"] == SET_VALUE] == [step["step_id"]]
    if after == "edited":
        assert final["task"]["error"]["code"] == "PRECONDITION_CHANGED"
        assert desktop.value == "edited while paused" and not desktop.calls
    else:
        assert desktop.calls == 1 and desktop.value == "expected" and desktop.input_stamp == 24


def test_manual_pause_receipt_is_stable_after_resume_and_execution(auto):
    ctl, desktop = auto
    tid = ctl.create_task(uid(), "manual")["task"]["task_id"]
    prepared = ctl.prepare_step(uid(), tid, SET_VALUE, {"target": TARGET, "control": CONTROL, "value": "after"})
    step = prepared["steps"][-1]
    ctl.decide_authorization(uid(), tid, step["authorization_id"], "grant")
    samples = iter([InputSample(1, 1000), InputSample(2, 900)])
    ctl.activity = DesktopActivity(sample=lambda: next(samples))
    command = uid(), tid, step["step_id"]
    paused = ctl.execute_step(*command)
    assert paused["task"]["status"] == "PAUSED" and not paused["executions"]
    assert ctl.execute_step(*command) == paused
    ctl.resume_task(uid(), tid)
    assert not desktop.calls
    ctl.activity = DesktopActivity(sample=lambda: InputSample(3, 900))
    result = ctl.execute_step(uid(), tid, step["step_id"])
    assert result["task"]["status"] == "VERIFYING" and desktop.calls == 1
    assert "input_stamp" not in json.dumps(result)
    assert ctl.execute_step(*command) == paused and desktop.calls == 1


def test_grant_expiring_during_quiet_period_is_not_a_loop_failure(auto):
    ctl, desktop = auto
    tid = start(ctl)
    grant = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"][-1]

    def expire(_):
        with ctl.store.transaction() as db:
            item = ctl.store.read(db, "authorizations", grant["authorization_id"])
            item["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            ctl.store.save(db, "authorizations", item)

    ctl.activity = DesktopActivity(sample=lambda: InputSample(1, 0), wait=expire)
    ctl.decide_authorization(uid(), tid, grant["authorization_id"], "grant")
    final = wait_for(ctl, tid, "CANCELLED")
    assert final["task"]["error"]["code"] == "AUTHORIZATION_EXPIRED" and not desktop.calls
    assert final["authorizations"][-1]["status"] == "EXPIRED"
    assert not any(e["type"] == "agent.planning.failed" for e in ctl.list_events(tid))


def test_cancel_during_quiet_period_does_not_wait_for_dispatch_or_submit_a_stale_write(auto):
    ctl, desktop = auto
    entered, release = Event(), Event()

    def wait(_):
        entered.set()
        assert release.wait(4)

    ctl.loop.wake = lambda task: None
    ctl.activity = DesktopActivity(sample=lambda: InputSample(1, QUIET_MS if release.is_set() else 0), wait=wait)
    tid = ctl.create_task(uid(), "expected", mode="auto", access="full")["task"]["task_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        advance = pool.submit(ctl.loop._advance, tid)
        try:
            assert entered.wait(2)
            cancelled = pool.submit(ctl.cancel_task, uid(), tid).result(timeout=2)
            assert cancelled["task"]["status"] == "CANCELLED"
        finally:
            release.set()
        advance.result(timeout=2)
    assert ctl.get_task(tid) == cancelled and not desktop.calls
    assert cancelled["authorizations"][-1]["status"] == "REVOKED"


@pytest.mark.parametrize("field,value,expected", [
    ("agent_access", "full", "AWAITING_CONFIRMATION"),
    ("planner_model", {"model_id": "legacy"}, "FAILED"),
])
def test_legacy_metadata_cannot_grant_access_or_choose_a_model(auto, field, value, expected):
    ctl, desktop = auto
    ctl.loop.wake = lambda task: None
    tid = start(ctl)
    with ctl.store.transaction() as db:
        task = ctl.store.read(db, "tasks", tid)
        task["metadata"][field] = value
        ctl.store.save(db, "tasks", task)
    ctl.loop._advance(tid)
    detail = ctl.get_task(tid)
    assert detail["task"]["status"] == expected
    if field == "planner_model":
        assert detail["task"]["error"]["code"] == "PLANNER_UNAVAILABLE"
        assert not detail["steps"]
    assert desktop.calls == 0


def test_full_access_still_refuses_to_overwrite_a_changed_value(auto):
    ctl, desktop = auto

    def changed(detail):
        tool, inputs = plan(detail)
        if tool == SET_VALUE:
            desktop.value = "edited after observation"
        return tool, inputs

    ctl.loop.planner = changed
    tid = ctl.create_task(uid(), "expected", mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "FAILED")
    assert detail["task"]["error"]["code"] == "PRECONDITION_CHANGED"
    assert desktop.value == "edited after observation" and desktop.calls == 0


@pytest.mark.parametrize("verifiable", [True, False])
def test_full_access_invoke_requires_a_condition_and_never_assumes_success(auto, verifiable):
    ctl, desktop = auto

    def invoke(detail):
        if len(detail["steps"]) < 3:
            return plan(detail)
        inputs = {"target": TARGET, "control": CONTROL}
        if verifiable:
            inputs["verification"] = {"control": CONTROL, "property": "is_enabled", "expected": False}
        return INVOKE, inputs

    ctl.loop.planner = invoke
    tid = ctl.create_task(uid(), "invoke", mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "UNKNOWN" if verifiable else "FAILED")
    if verifiable:
        assert detail["authorizations"][-1]["risk_level"] == "HIGH"
        assert detail["task"]["recovery_required"] and desktop.calls == 1
    else:
        assert len(detail["authorizations"]) == 3 and desktop.calls == 0


@pytest.mark.parametrize("reason", ["deny", "expire", "expired_on_refresh", "changed"])
def test_pending_write_never_replaces_a_changed_or_unapproved_value(auto, reason):
    ctl, desktop = auto
    tid = start(ctl)
    grant = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"][-1]
    if reason in ("expire", "expired_on_refresh"):
        with ctl.store.transaction() as db:
            grant["expires_at"] = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
            ctl.store.save(db, "authorizations", grant)
        if reason == "expire":
            ctl.list_authorizations(tid)
        else:
            assert ctl.get_task(tid)["task"]["status"] == "CANCELLED"
    else:
        if reason == "changed":
            desktop.value = "edited by a person"
        ctl.decide_authorization(uid(), tid, grant["authorization_id"], "deny" if reason == "deny" else "grant")
    final = wait_for(ctl, tid, "FAILED" if reason == "changed" else "CANCELLED")
    assert desktop.calls == 0
    if reason == "changed":
        assert desktop.value == "edited by a person"
        assert final["task"]["error"]["code"] == "PRECONDITION_CHANGED"
        assert final["executions"][-1]["executed"] is False


def test_resume_after_inflight_read_and_no_repeat(auto):
    ctl, desktop = auto
    entered, release = Event(), Event()
    original = desktop.list_windows

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)

    desktop.list_windows = blocked
    tid = start(ctl)
    assert entered.wait(2)
    assert ctl.pause_task(uid(), tid)["task"]["status"] == "PAUSED"
    release.set()
    deadline = time.monotonic() + 3
    while ctl.get_task(tid)["task"]["active_execution_id"] and time.monotonic() < deadline:
        time.sleep(0.01)
    ctl.resume_task(uid(), tid)
    detail = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
    assert [e["tool_id"] for e in detail["executions"]] == [LIST, INSPECT, CAPABILITIES]


def test_history_size_is_checked_before_requesting_another_decision(auto, monkeypatch):
    ctl, desktop = auto
    monkeypatch.setattr("openpilot_runtime.agent.controller.MAX_HISTORY_BYTES", 1500)
    calls = []

    def observe(detail):
        assert not calls, "No model request should be sent once the history is full"
        calls.append(detail["task"]["version"])
        return LIST, {}

    ctl.loop.planner = observe
    tid = start(ctl)
    detail = wait_for(ctl, tid, "FAILED")
    assert len(calls) == 1 == len(detail["executions"])
    assert detail["task"]["error"]["code"] == "TASK_HISTORY_LIMIT"
    assert desktop.calls == 0


@pytest.mark.parametrize("access", ["confirm", "full"])
def test_late_write_is_not_replayed_or_reported_as_success(auto, access):
    ctl, desktop = auto
    tid = ctl.create_task(uid(), "late", mode="auto", access=access)["task"]["task_id"]
    if access == "confirm":
        pending = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
        ctl.decide_authorization(uid(), tid, pending["steps"][-1]["authorization_id"], "grant")
    detail = wait_for(ctl, tid, "UNKNOWN")
    assert detail["task"]["recovery_required"]
    deadline = time.monotonic() + 3
    while ctl.get_task(tid)["task"]["active_execution_id"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ctl.get_task(tid)["task"]["status"] == "UNKNOWN"
    assert desktop.calls == 1
    assert ctl.recover_task(uid(), tid)["task"]["status"] == "COMPLETED"
    assert desktop.calls == 1


def test_cancel_settled_unknown_stops_offering_recovery(auto):
    ctl, desktop = auto
    tid = start(ctl, "unknown")
    pending = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
    ctl.decide_authorization(uid(), tid, pending["steps"][-1]["authorization_id"], "grant")
    assert wait_for(ctl, tid, "UNKNOWN")["task"]["recovery_required"]
    final = ctl.cancel_task(uid(), tid)
    assert final["task"]["status"] == "CANCELLED" and not final["task"]["recovery_required"]
    assert final["executions"][-1]["status"] == "UNKNOWN" and desktop.calls == 1


@pytest.mark.parametrize("changed", [False, True])
def test_resume_after_pause_during_unknown_write_rechecks_without_replay(auto, changed):
    ctl, desktop = auto
    entered, release = Event(), Event()
    original = desktop.set_value

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)

    desktop.set_value = blocked
    tid = start(ctl, "unknown")
    pending = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
    ctl.decide_authorization(uid(), tid, pending["steps"][-1]["authorization_id"], "grant")
    assert entered.wait(2)
    assert ctl.pause_task(uid(), tid)["task"]["status"] == "UNKNOWN"
    release.set()
    deadline = time.monotonic() + 3
    while ctl.get_task(tid)["task"]["active_execution_id"] and time.monotonic() < deadline:
        time.sleep(0.01)
    recovered = ctl.recover_task(uid(), tid)
    assert recovered["task"]["status"] == "PAUSED"
    assert recovered["steps"][-1]["status"] == "UNKNOWN"
    if changed:
        desktop.value = "edited while paused"
    ctl.resume_task(uid(), tid)
    final = wait_for(ctl, tid, "FAILED" if changed else "COMPLETED")
    assert final["task"]["result"]["evidence"]["observed"] == desktop.value
    assert desktop.calls == 1


def test_unsafe_planner_exception_is_never_persisted(auto):
    ctl, desktop = auto

    def fail(detail):
        raise AgentError("PLANNER_INVALID_RESPONSE", "private-upstream-response")

    ctl.loop.planner = fail
    tid = start(ctl)
    detail = wait_for(ctl, tid, "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_INVALID_RESPONSE"
    assert "private-upstream-response" not in json.dumps([detail, ctl.list_events(tid)])
    assert desktop.calls == 0 and not detail["steps"]


@pytest.mark.parametrize("cancel", [True, False])
@pytest.mark.parametrize("prior_reads", [0, 10])
def test_stale_decision_does_not_survive_pause_resume_or_cancel(auto, cancel, prior_reads):
    ctl, desktop = auto
    entered, release, done = Event(), Event(), Event()

    def slow(detail):
        if len(detail["steps"]) < prior_reads:
            return LIST, {"title": str(len(detail["steps"]))}
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
            return LIST, {"title": "obsolete"}
        return plan({**detail, "steps": detail["steps"][prior_reads:]})

    ctl.loop.planner = slow
    original = ctl.loop._run

    def run(task_id):
        original(task_id)
        done.set()

    ctl.loop._run = run
    tid = start(ctl)
    assert entered.wait(2)
    if cancel:
        ctl.cancel_task(uid(), tid)
    else:
        ctl.pause_task(uid(), tid)
        ctl.resume_task(uid(), tid)
    release.set()
    assert done.wait(3)
    detail = ctl.get_task(tid)
    if cancel:
        assert detail["task"]["status"] == "CANCELLED" and len(detail["steps"]) == prior_reads
    else:
        assert detail["task"]["status"] == "AWAITING_CONFIRMATION"
        assert detail["steps"][prior_reads]["input"]["title"] is None
    assert desktop.calls == 0
