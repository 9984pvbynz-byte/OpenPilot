"""Exercise both decision engines against the same durable, synthetic desktop."""

from contextlib import closing, contextmanager, nullcontext
from itertools import product
import multiprocessing
import os
from threading import Event, current_thread
from typing import get_args
from unittest.mock import Mock

import pytest

from fixtures.agent_runtime import Desktop
from openpilot_runtime.agent import native_core
from openpilot_runtime.agent.contracts import AgentError, AuthorizationStatus, TaskStatus, TaskStep, VerificationStatus
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.decisions import AgentCore
from openpilot_runtime.agent.native_core import NativeAgentCore
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import LIST, SET_VALUE
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.model_provider import ModelStore
from test_agent_loop import plan, start, uid, wait_for
from test_agent_planner import configured, reply
from test_agent_sequence import wait_for_settlement


requires_native = pytest.mark.skipif(
    not NativeAgentCore.available(), reason="Build the Rust Agent Core release library to run this variant",
)
FLAGS = (False, True)
STEPS = (None, *get_args(TaskStep.model_fields["status"].annotation))


def test_explicit_native_request_cannot_fall_back_to_python(tmp_path, monkeypatch):
    monkeypatch.setattr(native_core, "_LIBRARY", tmp_path / "missing.dll")
    with pytest.raises(AgentError) as exc:
        NativeAgentCore()
    assert exc.value.code == "AGENT_CORE_UNAVAILABLE"
    assert str(tmp_path) not in str(exc.value)


def test_native_rejects_a_stale_abi_and_an_inconsistent_reply(monkeypatch):
    library = Mock(spec=[])
    monkeypatch.setattr(native_core.ctypes, "CDLL", lambda path: library)
    with pytest.raises(AgentError) as exc:
        NativeAgentCore()
    assert exc.value.code == "AGENT_CORE_UNAVAILABLE"
    library = Mock()
    library.openpilot_decide_v1.return_value = b"EXECUTE"
    with NativeAgentCore() as engine:
        with pytest.raises(AgentError) as exc:
            engine.turn(auto=True, status="PLANNING", active=False, recovery_required=False,
                        step="PREPARED", grant="PENDING", condition=True, checkpoint=False)
        assert exc.value.code == "AGENT_CORE_INVALID"
    with pytest.raises(AgentError) as exc:
        engine.verification_target("VERIFIED", continuing=False, recovering=False, pause=False, cancel=False)
    assert exc.value.code == "AGENT_CORE_UNAVAILABLE"


@requires_native
@pytest.mark.parametrize("operation,domains", [
    ("turn", dict(auto=FLAGS, status=get_args(TaskStatus), active=FLAGS, recovery_required=FLAGS,
                  step=STEPS, grant=(None, *get_args(AuthorizationStatus)), condition=FLAGS, checkpoint=FLAGS)),
    ("control", dict(action=("pause", "resume", "cancel"), status=get_args(TaskStatus), auto=FLAGS,
                     recovery_required=FLAGS, executing=FLAGS, verifying=FLAGS, reading=FLAGS,
                     step=STEPS, granted=FLAGS, verified=FLAGS)),
    ("verification_target", dict(state=get_args(VerificationStatus), continuing=FLAGS, recovering=FLAGS,
                                 pause=FLAGS, cancel=FLAGS)),
])
def test_native_decisions_match_python_for_all_contract_combinations(operation, domains):
    # Include even unreachable combinations: this checks equivalence, not task validity.
    assert all(domains.values())
    with NativeAgentCore() as core:
        reference = getattr(AgentCore, operation)
        native = getattr(core, operation)
        for values in product(*domains.values()):
            fields = dict(zip(domains, values, strict=True))
            assert native(**fields) == reference(**fields), fields


def scripted_plan(detail):
    tool, inputs = plan(detail)
    if tool == SET_VALUE:
        inputs["timeout_ms"] = 4000  # A barrier, not a UIA timeout, interrupts the write.
    return tool, inputs


@contextmanager
def session(path, engine, desktop, planner=scripted_plan):
    engine_context = NativeAgentCore() if engine == "rust" else nullcontext()
    with (engine_context as core, closing(ModelStore(path / "tasks.db")) as db,
          closing(DesktopWorker(lambda: nullcontext(desktop))) as worker):
        native = Mock(wraps=core) if core is not None else None
        with closing(ExecutionController(AgentStore(db), ToolExecutor(worker), planner=planner, core=native)) as ctl:
            yield ctl, native


@pytest.fixture(params=["python", pytest.param("rust", marks=requires_native)])
def runtime(request, tmp_path):
    desktop = Desktop()
    with session(tmp_path, request.param, desktop) as (ctl, native):
        yield ctl, desktop, native
        if native is not None:
            native.next_action.assert_called()


@pytest.mark.parametrize("decision", ["grant", "deny"])
def test_decision_replay_returns_original_receipt_without_waking_another_writer(runtime, decision):
    ctl, desktop, _ = runtime
    tid = start(ctl)
    pending = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
    assert desktop.calls == 0
    args = uid(), tid, pending["steps"][-1]["authorization_id"]
    granted = decision == "grant"
    receipt = ctl.decide_authorization(*args, decision)
    assert receipt["authorizations"][-1]["status"] == ("GRANTED" if granted else "DENIED")
    current = wait_for(ctl, tid, "COMPLETED" if granted else "CANCELLED")
    assert current["authorizations"][-1]["status"] == ("CONSUMED" if granted else "DENIED")
    assert ctl.decide_authorization(*args, decision) == receipt
    with pytest.raises(AgentError) as caught:
        ctl.decide_authorization(*args, "deny" if granted else "grant")
    assert (caught.value.code, caught.value.http_status) == ("COMMAND_CONFLICT", 409)
    assert ctl.get_task(tid) == current
    assert desktop.calls == int(granted)


@pytest.mark.parametrize("cancel", [True, False])
def test_late_write_decision_loses_its_version_even_after_resume(runtime, cancel):
    ctl, desktop, native = runtime
    entered, release = Event(), Event()
    drivers = []

    def delayed(detail):
        tool, inputs = scripted_plan(detail)
        if tool == SET_VALUE and not entered.is_set():
            drivers.append(current_thread())
            entered.set()
            assert release.wait(5)
            return tool, {**inputs, "value": "stale"}
        return tool, inputs

    ctl.loop.planner = delayed
    tid = ctl.create_task(uid(), "fresh", mode="auto", access="full")["task"]["task_id"]
    try:
        assert entered.wait(5)
        if cancel:
            ctl.cancel_task(uid(), tid)
        else:
            ctl.pause_task(uid(), tid)
            ctl.resume_task(uid(), tid)
    finally:
        release.set()
    drivers[0].join(5)
    assert not drivers[0].is_alive()
    result = wait_for(ctl, tid, "CANCELLED" if cancel else "COMPLETED")
    writes = [s["input"]["value"] for s in result["steps"] if s["tool_id"] == SET_VALUE]
    assert writes == ([] if cancel else ["fresh"])
    assert desktop.calls == len(writes)
    if native is not None:
        assert [call.kwargs["action"] for call in native.control.call_args_list] == (
            ["cancel"] if cancel else ["pause", "resume"]
        )


def test_repeated_observation_stops_before_second_dispatch(runtime, configured):
    ctl, desktop, _ = runtime
    ctl.loop.planner, adapter = configured
    adapter.generate.side_effect = [reply(LIST, title="Fixture"), reply(LIST, title="fixture")]
    failed = wait_for(ctl, start(ctl), "FAILED")
    assert failed["task"]["error"]["code"] == "PLANNER_NO_PROGRESS"
    assert [item["tool_id"] for item in failed["executions"]] == [LIST]
    assert adapter.generate.call_count == 2 and desktop.calls == 0


def test_cancel_during_write_blocks_recovery_until_settlement(runtime):
    ctl, desktop, _ = runtime
    entered, release = Event(), Event()
    write = desktop.set_value

    def blocked(**kwargs):
        entered.set()
        assert release.wait(5)
        return write(**kwargs)

    desktop.set_value = blocked
    tid = ctl.create_task(uid(), "expected", mode="auto", access="full")["task"]["task_id"]
    try:
        assert entered.wait(5)
        task = ctl.cancel_task(uid(), tid)["task"]
        assert task["status"] == "UNKNOWN" and task["recovery_required"] and task["active_execution_id"]
        with pytest.raises(AgentError) as caught:
            ctl.recover_task(uid(), tid)
        assert caught.value.code == "EXECUTION_IN_PROGRESS"
    finally:
        release.set()
    assert wait_for_settlement(ctl, tid)["task"]["status"] == "UNKNOWN"
    recovered = ctl.recover_task(uid(), tid)
    assert recovered["task"]["status"] == "CANCELLED"
    assert recovered["task"]["result"]["evidence"]["observed"] == "expected"
    assert desktop.calls == 1


def crash_during_write(path, engine):
    """A separate process dies after the synthetic effect but before its result."""
    desktop = Desktop()
    write = desktop.set_value

    def crash(**kwargs):
        write(**kwargs)
        (path / "field.txt").write_text(desktop.value, encoding="utf-8")
        os._exit(47)

    desktop.set_value = crash
    with session(path, engine, desktop) as (ctl, _):
        ctl.create_task(uid(), "written", mode="auto", access="full")
        Event().wait(8)
        raise AssertionError("No synthetic write reached the crash point")


@pytest.mark.parametrize("writer,reader", [
    ("python", "python"),
    pytest.param("rust", "rust", marks=requires_native),
    pytest.param("python", "rust", marks=requires_native),
    pytest.param("rust", "python", marks=requires_native),
])
def test_process_crash_preserves_running_receipt_and_only_allows_readback(tmp_path, writer, reader):
    child = multiprocessing.get_context("spawn").Process(target=crash_during_write, args=(tmp_path, writer))
    child.start()
    try:
        child.join(15)
        assert child.exitcode == 47
    finally:
        if child.is_alive():
            child.kill()
            child.join(5)
        child.close()

    desktop = Desktop()
    desktop.value = (tmp_path / "field.txt").read_text(encoding="utf-8")
    desktop.capabilities = Mock(wraps=desktop.capabilities)
    planner = Mock(side_effect=AssertionError("Recovery must not request a new plan"))
    with session(tmp_path, reader, desktop, planner) as (ctl, native):
        task, = ctl.list_tasks()
        tid = task["task_id"]
        assert task["status"] == "UNKNOWN" and task["recovery_required"]
        interrupted = ctl.get_task(tid)
        last = interrupted["executions"][-1]
        assert last["status"] == "UNKNOWN" and last["error"]["code"] == "RUNTIME_RESTARTED"
        assert interrupted["authorizations"][-1]["status"] == "CONSUMED"
        event, = (e for e in ctl.list_events(tid) if e["type"] == "tool.execution.started"
                  and e["data"]["execution_id"] == last["execution_id"])
        command = event["correlation_id"], tid, last["step_id"]
        reserved = ctl.execute_step(*command)
        assert reserved["task"]["status"] == "EXECUTING"
        assert reserved["executions"][-1]["status"] == "RUNNING"
        assert ctl.get_task(tid) == interrupted
        desktop.capabilities.assert_not_called()
        recover = uid(), tid
        completed = ctl.recover_task(*recover)
        assert completed["task"]["status"] == "COMPLETED"
        assert completed["task"]["result"]["evidence"]["observed"] == "written"
        assert ctl.recover_task(*recover) == completed
        assert ctl.execute_step(*command) == reserved
        assert ctl.get_task(tid) == completed
        desktop.capabilities.assert_called_once()
        planner.assert_not_called()
        if native is not None:
            native.verification_target.assert_called_once()
        assert desktop.calls == 0
