"""Durability, authorization and uncertain native execution invariants."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import subprocess
import sys
from threading import Event
from uuid import uuid4

import pytest

from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.ownership import ExecutionOwnership
from openpilot_runtime.agent.state_machine import check_transition
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.model_provider.storage import ModelStore


def uid():
    return str(uuid4())


class FakeRegistry:
    def list_definitions(self):
        return [{"tool_id": "desktop.control.set_value"}]


class FakeExecutor:
    def __init__(self):
        self.registry = FakeRegistry()
        self.calls = []
        self.verifications = 0
        self.entered, self.release = Event(), Event()
        self.block = False
        self.outcome = {"status": "SUCCEEDED", "executed": True, "verification_status": "VERIFIED", "evidence": {"fresh": True}, "output": {"observed": "expected"}, "error": None, "work_may_continue": False}
        self.verification_outcome = {"verification_status": "VERIFIED", "evidence": {"fresh": True, "observed": "expected"}}
        self.late_callback = None
        self.native_pending = True

    def validate(self, tool_id, inputs):
        if tool_id not in ("desktop.control.set_value", "desktop.windows.list") or not isinstance(inputs, dict):
            raise AgentError("INVALID_TOOL_INPUT", "Invalid tool.", 422)
        return dict(inputs)

    def normalize_verification(self, tool_id, inputs, verification=None):
        if tool_id == "desktop.windows.list":
            return None
        return verification or {"target": {"hwnd": 1, "pid": 2}, "control": {"runtime_id": [3]}, "property": "value", "expected": inputs.get("value", "expected")}

    def risk_level(self, tool_id):
        return "LOW" if tool_id == "desktop.windows.list" else "HIGH"

    def execute(self, tool_id, inputs, request_id, *, on_submitted=None):
        self.calls.append((tool_id, inputs, request_id))
        if on_submitted:
            on_submitted()
        self.entered.set()
        if self.block:
            assert self.release.wait(5)
        return dict(self.outcome)

    def verify(self, step, request_id, *, on_submitted=None):
        if on_submitted:
            on_submitted()
        self.verifications += 1
        return self.verification_outcome

    def on_late_result(self, request_id, callback):
        if not self.native_pending:
            return False
        self.late_callback = callback
        return True

    def is_active(self, request_id):
        return self.native_pending


@pytest.fixture
def core(tmp_path):
    shared = ModelStore(tmp_path / "models.sqlite3")
    executor = FakeExecutor()
    controller = ExecutionController(AgentStore(shared), executor)
    yield controller, executor, shared
    controller.close()
    controller.ownership.close()
    shared.close()


def prepared(controller, *, readonly=False):
    detail = controller.create_task(uid(), "Verify an explicit manual condition")
    task_id = detail["task"]["task_id"]
    detail = controller.prepare_step(uid(), task_id, "desktop.windows.list" if readonly else "desktop.control.set_value", {} if readonly else {"value": "expected"})
    return task_id, detail["steps"][-1]["step_id"], detail["authorizations"][-1]["authorization_id"]


def granted(controller):
    task_id, step_id, authorization_id = prepared(controller)
    controller.decide_authorization(uid(), task_id, authorization_id, "grant")
    return task_id, step_id


def error(code, callback):
    with pytest.raises(AgentError) as caught:
        callback()
    assert caught.value.code == code


def test_component_migration_preserves_model_schema_and_same_connection(core):
    controller, _, shared = core
    with shared._transaction() as db:
        assert dict(db.execute("SELECT name,value FROM schema_metadata")) == {"schema_version": 1, "agent_schema_version": 2}
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} >= {"tasks", "task_steps", "agent_events", "tool_executions", "authorizations", "agent_commands", "model_channels", "model_routes"}
    assert controller.store.shared is shared


def test_command_idempotency_and_parameter_conflict(core):
    controller, _, _ = core
    command = uid()
    first = controller.create_task(command, "A real task")
    assert controller.create_task(command, "A real task") == first
    assert len(controller.list_tasks()) == 1
    error("COMMAND_CONFLICT", lambda: controller.create_task(command, "Different task"))
    assert len(controller.list_events(first["task"]["task_id"])) == 1


@pytest.mark.parametrize("current,target", [("CREATED", "UNDERSTANDING"), ("CREATED", "PLANNING"), ("EXECUTING", "UNKNOWN"), ("UNKNOWN", "VERIFYING"), ("PAUSED", "EXECUTING")])
def test_documented_state_transitions(current, target):
    check_transition(current, target)


@pytest.mark.parametrize("current,target", [("CREATED", "COMPLETED"), ("UNKNOWN", "EXECUTING"), ("COMPLETED", "EXECUTING"), ("FAILED", "PLANNING")])
def test_invalid_state_transitions(current, target):
    error("INVALID_TASK_TRANSITION", lambda: check_transition(current, target))


def test_status_and_event_rollback_together(core):
    controller, _, _ = core
    detail = controller.create_task(uid(), "Atomic task")
    task_id = detail["task"]["task_id"]
    def invalid(db):
        task = controller.store.read(db, "tasks", task_id)
        controller.store.transition(db, task, "PLANNING")
        raise AgentError("FIXTURE_FAILURE", "Rollback this transaction.")
    error("FIXTURE_FAILURE", lambda: controller.store.command(uid(), {"test": "rollback"}, invalid))
    assert controller.get_task(task_id) == detail
    assert len(controller.list_events(task_id)) == 1


def test_sequence_replay_and_publish_failure_do_not_lose_events(core):
    controller, _, _ = core
    controller.store.on_event = lambda event: (_ for _ in ()).throw(OSError())
    task_id, _, _ = prepared(controller)
    events = controller.list_events(task_id)
    assert [item["sequence"] for item in events] == list(range(1, len(events) + 1))
    assert controller.list_events(task_id, 2) == events[2:]
    assert controller.get_task(task_id)["task"]["last_sequence"] == events[-1]["sequence"]


def test_no_grant_or_denied_grant_never_reaches_executor(core):
    controller, executor, _ = core
    task_id, step_id, authorization_id = prepared(controller)
    error("AUTHORIZATION_REQUIRED", lambda: controller.execute_step(uid(), task_id, step_id))
    controller.decide_authorization(uid(), task_id, authorization_id, "deny")
    error("AUTHORIZATION_REQUIRED", lambda: controller.execute_step(uid(), task_id, step_id))
    assert executor.calls == []


def test_expired_grant_persists_expiration_event_and_never_executes(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    with controller.store.transaction() as db:
        authorization = controller.store.records(db, "authorizations", task_id)[0]
        authorization["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        controller.store.save(db, "authorizations", authorization)
    error("AUTHORIZATION_EXPIRED", lambda: controller.execute_step(uid(), task_id, step_id))
    assert executor.calls == []
    assert controller.list_authorizations(task_id)[0]["status"] == "EXPIRED"
    assert "authorization.expired" in [event["type"] for event in controller.list_events(task_id)]


def test_scope_tampering_is_rejected(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    with controller.store.transaction() as db:
        step = controller.store.read(db, "task_steps", step_id)
        step["input"]["value"] = "tampered"
        controller.store.save(db, "task_steps", step)
    error("AUTHORIZATION_SCOPE_MISMATCH", lambda: controller.execute_step(uid(), task_id, step_id))
    assert executor.calls == []


def test_execute_is_single_use_and_completion_requires_separate_fresh_read(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    command = uid()
    result = controller.execute_step(command, task_id, step_id)
    assert result["task"]["status"] == "VERIFYING"
    assert result["authorizations"][0]["status"] == "CONSUMED"
    assert controller.execute_step(command, task_id, step_id) == result
    error("TASK_NOT_READY", lambda: controller.execute_step(uid(), task_id, step_id))
    assert len(executor.calls) == 1 and executor.verifications == 0
    final = controller.verify_task(uid(), task_id)
    assert final["task"]["status"] == "COMPLETED"
    assert final["task"]["result"]["evidence"]["fresh"] is True
    assert executor.verifications == 1


@pytest.mark.parametrize("state,expected", [("FAILED", "FAILED"), ("UNKNOWN", "UNKNOWN")])
def test_final_verification_preserves_distinct_failure_and_uncertainty(core, state, expected):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    controller.execute_step(uid(), task_id, step_id)
    executor.verification_outcome = {"verification_status": state}
    assert controller.verify_task(uid(), task_id)["task"]["status"] == expected


def test_readonly_step_gets_exact_automatic_grant_but_does_not_complete_goal(core):
    controller, executor, _ = core
    task_id, step_id, _ = prepared(controller, readonly=True)
    result = controller.execute_step(uid(), task_id, step_id)
    assert result["task"]["status"] == "VERIFYING"
    error("VERIFICATION_REQUIRED", lambda: controller.verify_task(uid(), task_id))
    assert len(executor.calls) == 1


def test_unknown_blocks_resume_replay_and_new_steps_then_recovers_by_read(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    executor.outcome.update(status="UNKNOWN", verification_status="UNKNOWN", executed=None)
    result = controller.execute_step(uid(), task_id, step_id)
    assert result["task"]["status"] == "UNKNOWN"
    error("RECOVERY_REQUIRED", lambda: controller.resume_task(uid(), task_id))
    error("TASK_NOT_READY", lambda: controller.execute_step(uid(), task_id, step_id))
    error("TASK_NOT_READY", lambda: controller.prepare_step(uid(), task_id, "desktop.control.set_value", {"value": "again"}))
    assert controller.recover_task(uid(), task_id)["task"]["status"] == "COMPLETED"
    assert len(executor.calls) == 1 and executor.verifications == 1


def test_pause_resume_and_cancel_prevent_new_execution(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    assert controller.pause_task(uid(), task_id)["task"]["status"] == "PAUSED"
    error("TASK_NOT_READY", lambda: controller.execute_step(uid(), task_id, step_id))
    controller.resume_task(uid(), task_id)
    assert controller.cancel_task(uid(), task_id)["task"]["status"] == "CANCELLED"
    error("TASK_NOT_READY", lambda: controller.execute_step(uid(), task_id, step_id))
    assert executor.calls == []


@pytest.mark.parametrize("action", ["pause_task", "cancel_task"])
def test_control_during_native_call_records_uncertainty_without_pretend_cancel(core, action):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    executor.block = True
    with ThreadPoolExecutor() as pool:
        running = pool.submit(controller.execute_step, uid(), task_id, step_id)
        assert executor.entered.wait(2)
        controlled = getattr(controller, action)(uid(), task_id)
        assert controlled["task"]["status"] == "UNKNOWN"
        assert controlled["task"]["active_execution_id"] is not None
        executor.release.set()
        final = running.result(2)
    assert final["task"]["status"] == "UNKNOWN"
    assert final["task"]["active_execution_id"] is None
    assert len(executor.calls) == 1


def test_timeout_late_result_does_not_resurrect_unknown_task(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    executor.outcome.update(status="UNKNOWN", verification_status="UNKNOWN", executed=None, work_may_continue=True)
    controller.execute_step(uid(), task_id, step_id)
    error("EXECUTION_IN_PROGRESS", lambda: controller.recover_task(uid(), task_id))
    executor.late_callback({"status": "SUCCEEDED", "executed": True, "verification_status": "VERIFIED", "work_may_continue": False})
    detail = controller.get_task(task_id)
    assert detail["task"]["status"] == "UNKNOWN"
    assert detail["task"]["active_execution_id"] is None
    assert detail["executions"][0]["status"] == "SUCCEEDED"
    assert len(executor.calls) == 1


def test_native_uncertainty_with_returned_future_allows_only_fresh_recovery(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    executor.native_pending = False
    executor.outcome.update(status="UNKNOWN", verification_status="UNKNOWN", executed=None, work_may_continue=True)
    detail = controller.execute_step(uid(), task_id, step_id)
    assert detail["task"]["status"] == "UNKNOWN"
    assert detail["task"]["active_execution_id"] is None
    assert detail["executions"][0]["work_may_continue"] is True
    assert controller._active_requests == set()
    assert controller.recover_task(uid(), task_id)["task"]["status"] == "COMPLETED"
    assert len(executor.calls) == 1


def test_second_owner_can_read_but_cannot_execute_or_recover(core):
    controller, _, shared = core
    task_id, _ = granted(controller)
    other = ExecutionController(AgentStore(shared), FakeExecutor())
    assert not other.ownership.owned
    assert other.get_task(task_id)["task"]["status"] == "AWAITING_CONFIRMATION"
    error("EXECUTION_OWNER_UNAVAILABLE", lambda: other.create_task(uid(), "Not owner"))
    error("EXECUTION_OWNER_UNAVAILABLE", lambda: other.recover_task(uid(), task_id))
    other.close()


def test_os_owner_is_exclusive_across_processes(core):
    _, _, shared = core
    code = "from openpilot_runtime.agent.ownership import ExecutionOwnership; import sys; lock=ExecutionOwnership(sys.argv[1]); print(int(lock.owned)); lock.close()"
    result = subprocess.run([sys.executable, "-c", code, shared.path], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0"


def test_restart_recovery_revokes_old_authorization_and_never_replays(core):
    controller, executor, shared = core
    task_id, step_id = granted(controller)
    controller.close()
    restarted = ExecutionController(AgentStore(shared), executor)
    try:
        detail = restarted.get_task(task_id)
        assert detail["task"]["status"] == "UNKNOWN"
        assert detail["task"]["recovery_required"] is True
        assert detail["authorizations"][0]["status"] == "REVOKED"
        error("TASK_NOT_READY", lambda: restarted.execute_step(uid(), task_id, step_id))
        assert executor.calls == []
    finally:
        restarted.close()


def test_task_history_survives_database_reopen(core):
    controller, _, shared = core
    task_id, step_id = granted(controller)
    controller.execute_step(uid(), task_id, step_id)
    controller.verify_task(uid(), task_id)
    expected = controller.get_task(task_id)
    controller.close()
    reopened = ModelStore(shared.path)
    try:
        assert AgentStore(reopened).get_task(task_id) == expected
    finally:
        reopened.close()


def test_dispatch_lock_covers_commit_until_native_admission_but_not_native_wait(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    admission_entered, allow_admission, control_attempted = Event(), Event(), Event()
    original = executor.execute
    executor.block = True
    def delayed_admission(*args, **kwargs):
        admission_entered.set()
        assert allow_admission.wait(3)
        return original(*args, **kwargs)
    executor.execute = delayed_admission
    def cancel():
        control_attempted.set()
        return controller.cancel_task(uid(), task_id)
    with ThreadPoolExecutor() as pool:
        running = pool.submit(controller.execute_step, uid(), task_id, step_id)
        assert admission_entered.wait(2)
        cancelling = pool.submit(cancel)
        assert control_attempted.wait(2)
        assert not cancelling.done()
        allow_admission.set()
        assert executor.entered.wait(2)
        cancelled = cancelling.result(2)
        assert cancelled["task"]["status"] == "UNKNOWN"
        executor.release.set()
        assert running.result(2)["task"]["status"] == "UNKNOWN"
    assert len(executor.calls) == 1


def test_concurrent_duplicate_execute_reuses_durable_running_record(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    executor.block = True
    command = uid()
    with ThreadPoolExecutor() as pool:
        first = pool.submit(controller.execute_step, command, task_id, step_id)
        assert executor.entered.wait(2)
        duplicate = controller.execute_step(command, task_id, step_id)
        assert duplicate["executions"][0]["status"] == "RUNNING"
        assert len(executor.calls) == 1
        executor.release.set()
        first.result(2)


def test_verification_blocks_replacement_and_late_read_cannot_resurrect_cancelled_task(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    controller.execute_step(uid(), task_id, step_id)
    entered, release = Event(), Event()
    original = executor.verify
    def blocked_verification(*args, **kwargs):
        result = original(*args, **kwargs)
        entered.set()
        assert release.wait(3)
        return result
    executor.verify = blocked_verification
    with ThreadPoolExecutor() as pool:
        reading = pool.submit(controller.verify_task, uid(), task_id)
        assert entered.wait(2)
        error("VERIFICATION_IN_PROGRESS", lambda: controller.verify_task(uid(), task_id))
        error("TASK_NOT_READY", lambda: controller.prepare_step(uid(), task_id, "desktop.windows.list", {}))
        assert controller.cancel_task(uid(), task_id)["task"]["status"] == "CANCELLED"
        release.set()
        assert reading.result(2)["task"]["status"] == "CANCELLED"


def test_completion_events_are_published_only_after_commit(core):
    controller, _, _ = core
    seen = []
    def observer(event):
        # A separate connection observes the committed state at notification time.
        shared = ModelStore(controller.store.shared.path)
        try:
            replay = AgentStore(shared).list_events(event["task_id"], event["sequence"] - 1, 1)
            assert replay == [event]
            seen.append(event["type"])
        finally:
            shared.close()
    controller.store.on_event = observer
    task_id, step_id = granted(controller)
    controller.execute_step(uid(), task_id, step_id)
    controller.verify_task(uid(), task_id)
    assert "tool.execution.completed" in seen
    assert "verification.completed" in seen
    assert "task.completed" in seen


def test_real_tool_executor_contract_composes_with_controller_and_fresh_capability_read(core):
    from concurrent.futures import Future
    from openpilot_runtime.agent.tool_executor import ToolExecutor
    from openpilot_runtime.agent.tools import SET_VALUE
    controller, _, _ = core
    bounds = {"left": 0, "top": 0, "right": 100, "bottom": 80, "width": 100, "height": 80}
    target, control = {"hwnd": 9, "pid": 20}, {"runtime_id": [42, 1]}
    calls = []
    class Worker:
        def submit(self, request_id, operation, arguments):
            calls.append(operation)
            if operation == "set-value":
                value = {"operation": operation, "verification_status": "VERIFIED", "action_performed": True, "work_may_continue": False, "observed": {"property": "value", "value": "expected"}, "diagnostics": []}
            else:
                assert operation == "capabilities"
                value = {"window": {**target, "title": "Fixture", "bounds": bounds}, "control": {"control_type": "EditControl", "name": "Fixture", "automation_id": "fixture", "class_name": "Edit", "bounds": bounds, "children": [], **control}, "exists": True, "patterns": {name: name == "ValuePattern" for name in ("InvokePattern", "ValuePattern", "TextPattern", "SelectionPattern", "TogglePattern", "ExpandCollapsePattern")}, "allowed_operations": ["set-value"], "is_enabled": True, "is_read_only": False, "is_password": False, "current_value": "expected", "value_truncated": False, "pattern_errors": []}
            result = Future()
            result.set_result(value)
            return result
    controller.executor = ToolExecutor(Worker())
    task_id = controller.create_task(uid(), "Verify the explicit input condition")["task"]["task_id"]
    detail = controller.prepare_step(uid(), task_id, SET_VALUE, {"target": target, "control": control, "value": "expected"})
    controller.decide_authorization(uid(), task_id, detail["authorizations"][0]["authorization_id"], "grant")
    assert controller.execute_step(uid(), task_id, detail["steps"][0]["step_id"])["task"]["status"] == "VERIFYING"
    assert controller.verify_task(uid(), task_id)["task"]["status"] == "COMPLETED"
    assert calls == ["set-value", "capabilities"]


def test_verified_claim_without_fresh_readback_evidence_cannot_complete(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    controller.execute_step(uid(), task_id, step_id)
    executor.verification_outcome = {"verification_status": "VERIFIED", "evidence": {}}
    detail = controller.verify_task(uid(), task_id)
    assert detail["task"]["status"] == "UNKNOWN"
    assert detail["task"]["error"]["code"] == "VERIFICATION_EVIDENCE_REQUIRED"


def test_late_verification_records_evidence_without_automatically_settling_unknown(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    controller.execute_step(uid(), task_id, step_id)
    executor.verification_outcome = {"verification_status": "UNKNOWN", "work_may_continue": True}
    assert controller.verify_task(uid(), task_id)["task"]["status"] == "UNKNOWN"
    executor.late_callback({"verification_status": "VERIFIED", "evidence": {"fresh": True, "observed": "expected"}})
    detail = controller.get_task(task_id)
    assert detail["task"]["status"] == "UNKNOWN"
    assert detail["task"]["result"]["late_verification"]["evidence"]["observed"] == "expected"
    assert controller.list_events(task_id)[-1]["data"]["settles_task"] is False


def test_process_crash_after_durable_reservation_recovers_unknown_without_native_replay(tmp_path):
    path = tmp_path / "crash.sqlite3"
    script = '''
import os, sys
from uuid import uuid4
from openpilot_runtime.model_provider.storage import ModelStore
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import SET_VALUE
class CrashAtNativeSubmit:
    def submit(self, *args):
        os._exit(0)
c = ExecutionController(AgentStore(ModelStore(sys.argv[1])), ToolExecutor(CrashAtNativeSubmit()))
u = lambda: str(uuid4())
t = c.create_task(u(), "Explicit crash-window fixture")["task"]["task_id"]
d = c.prepare_step(u(), t, SET_VALUE, {"target":{"hwnd":1,"pid":2},"control":{"runtime_id":[3]},"value":"fixture"})
c.decide_authorization(u(), t, d["authorizations"][0]["authorization_id"], "grant")
print(t, flush=True)
c.execute_step(u(), t, d["steps"][0]["step_id"])
'''
    process = subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True, text=True, timeout=10)
    assert process.returncode == 0, process.stderr
    task_id = process.stdout.strip()
    shared, executor = ModelStore(path), FakeExecutor()
    recovered = ExecutionController(AgentStore(shared), executor)
    try:
        detail = recovered.get_task(task_id)
        assert detail["task"]["status"] == "UNKNOWN"
        assert detail["task"]["active_execution_id"] is None
        assert detail["executions"][0]["status"] == "UNKNOWN"
        assert detail["executions"][0]["executed"] is None
        assert detail["executions"][0]["request_id"] == detail["executions"][0]["execution_id"]
        assert detail["executions"][0]["error"]["code"] == "RUNTIME_RESTARTED"
        assert executor.calls == []
    finally:
        recovered.close()
        shared.close()


def test_observer_does_not_expire_or_mutate_owner_authorizations(core):
    controller, _, shared = core
    task_id, _ = granted(controller)
    with controller.store.transaction() as db:
        authorization = controller.store.records(db, "authorizations", task_id)[0]
        authorization["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        controller.store.save(db, "authorizations", authorization)
    before = controller.get_task(task_id)
    observer = ExecutionController(AgentStore(shared), FakeExecutor())
    try:
        assert observer.list_authorizations(task_id)[0]["status"] == "GRANTED"
        assert controller.get_task(task_id) == before
    finally:
        observer.close()


def test_manual_observations_continue_until_history_size_limit(core):
    controller, executor, _ = core
    task_id = controller.create_task(uid(), "Inspect several windows")["task"]["task_id"]
    for index in range(12):
        detail = controller.prepare_step(uid(), task_id, "desktop.windows.list", {"title": str(index)})
        detail = controller.execute_step(uid(), task_id, detail["steps"][-1]["step_id"])
    assert len(detail["executions"]) == 12
    assert all(item["status"] == "SUCCEEDED" for item in detail["executions"])

    executor.outcome["output"] = {"body": "x" * 600_000}
    for _ in range(2):
        detail = controller.prepare_step(uid(), task_id, "desktop.windows.list", {})
        detail = controller.execute_step(uid(), task_id, detail["steps"][-1]["step_id"])
        assert detail["executions"][-1]["status"] == "SUCCEEDED"
    error("TASK_HISTORY_LIMIT", lambda: controller.prepare_step(uid(), task_id, "desktop.windows.list", {}))


def test_oversize_native_result_is_explicit(core):
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    executor.outcome["output"] = {"oversized": "x" * 1_048_576}
    result = controller.execute_step(uid(), task_id, step_id)
    assert result["task"]["status"] == "UNKNOWN"
    assert result["executions"][0]["output"] is None
    assert result["executions"][0]["error"]["code"] == "EXECUTION_RESULT_TOO_LARGE"


def test_future_agent_schema_is_rejected_without_overwriting_model_rows(tmp_path):
    shared = ModelStore(tmp_path / "version.sqlite3")
    with shared._transaction() as db:
        db.execute("INSERT INTO model_channels(id,document) VALUES ('preserved-fixture','preserved-document')")
        db.execute("INSERT INTO schema_metadata(name,value) VALUES ('agent_schema_version',99)")
    error("AGENT_SCHEMA_UNSUPPORTED", lambda: AgentStore(shared))
    with shared._transaction() as db:
        assert db.execute("SELECT value FROM schema_metadata WHERE name='agent_schema_version'").fetchone()[0] == 99
        assert db.execute("SELECT document FROM model_channels WHERE id='preserved-fixture'").fetchone()[0] == "preserved-document"
        assert db.execute("SELECT name FROM sqlite_master WHERE name='tasks'").fetchone() is None
    shared.close()


def test_expiry_between_commit_and_native_admission_prevents_dispatch(core, monkeypatch):
    import openpilot_runtime.agent.controller as controller_module
    controller, executor, _ = core
    task_id, step_id = granted(controller)
    # Move the logical deadline only after the durable reservation consumed the grant.
    monkeypatch.setattr(controller_module, "expired", lambda grant: grant["status"] == "CONSUMED")
    result = controller.execute_step(uid(), task_id, step_id)
    assert result["task"]["status"] == "FAILED"
    assert result["executions"][0]["executed"] is False
    assert result["authorizations"][0]["status"] == "EXPIRED"
    assert executor.calls == []
    assert "authorization.expired" in [event["type"] for event in controller.list_events(task_id)]
