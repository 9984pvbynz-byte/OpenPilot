"""Retry historical commands against isolated databases and fake native actions."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import json
import sqlite3
from threading import Event

import pytest

from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.ownership import ExecutionOwnership
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.model_provider.storage import ModelStore
from test_agent_core import FakeExecutor, granted, uid


@contextmanager
def opened(path):
    with closing(ModelStore(path)) as shared:
        executor = FakeExecutor()
        controller = ExecutionController(AgentStore(shared), executor)
        try:
            yield controller, executor
        finally:
            controller.close()
            controller.ownership.close()


@pytest.fixture
def legacy_database(tmp_path):
    path = tmp_path / "v1.sqlite3"
    # Copy only the original business tables. Build the v1 receipt independently
    # of the current writer, including the older step shape without newer defaults.
    with opened(tmp_path / "source.sqlite3") as (ctl, _):
        task_id, step_id = granted(ctl)
        execute = (uid(), task_id, step_id)
        old = ctl.execute_step(*execute)
        for field in ("continue_after_verify", "field_plan", "view_expired", "verified_evidence"):
            del old["steps"][0][field]
        payload = {"command": "execute", "task_id": task_id, "step_id": step_id}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with ctl.store.transaction() as source, closing(sqlite3.connect(path)) as db, db:
            for table in ("tasks", "task_steps", "authorizations", "tool_executions", "agent_events"):
                db.execute(source.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0])
                rows = source.execute(f"SELECT * FROM {table} ORDER BY rowid")
                placeholders = ",".join("?" for _ in rows.description)
                db.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
            db.execute("UPDATE task_steps SET document=?", (json.dumps(old["steps"][0]),))
            db.execute("CREATE TABLE schema_metadata(name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
            db.execute("INSERT INTO schema_metadata VALUES ('schema_version',1), ('agent_schema_version',1)")
            db.execute("CREATE TABLE agent_commands(command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, response TEXT NOT NULL)")
            db.execute("INSERT INTO agent_commands VALUES (?,?,?)", (execute[0], digest, json.dumps(old)))
    return path, execute, old


def test_upgrade_preserves_legacy_json_and_can_recover_the_same_task(legacy_database):
    path, execute, old = legacy_database
    task_id = execute[1]
    recover = (uid(), task_id)
    with opened(path) as (ctl, executor):
        with ctl.store.transaction() as db:
            assert dict(db.execute("SELECT name,value FROM schema_metadata")) == {"schema_version": 1, "agent_schema_version": 2}
        assert ctl.get_task(task_id)["task"]["status"] == "UNKNOWN"
        assert ctl.execute_step(*execute) == old
        completed = ctl.recover_task(*recover)
        assert completed["task"]["status"] == "COMPLETED"
        assert executor.calls == [] and executor.verifications == 1
    with opened(path) as (ctl, executor):
        assert ctl.execute_step(*execute) == old
        assert ctl.recover_task(*recover) == completed
        with pytest.raises(AgentError) as err:
            ctl.execute_step(execute[0], task_id, uid())
        assert (err.value.code, err.value.http_status) == ("COMMAND_CONFLICT", 409)
        assert executor.calls == [] and executor.verifications == 0


def test_failed_upgrade_rolls_back_even_after_seeding_some_records(legacy_database):
    path, _, old = legacy_database
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE authorizations SET document='broken'")
    with closing(ModelStore(path)) as shared, pytest.raises(AgentError) as err:
        AgentStore(shared)
    assert (err.value.code, err.value.http_status) == ("STORAGE_UNAVAILABLE", 503)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT value FROM schema_metadata WHERE name='agent_schema_version'").fetchone() == (1,)
        assert db.execute("SELECT name FROM sqlite_master WHERE name='agent_record_versions'").fetchone() is None
        assert json.loads(db.execute("SELECT response FROM agent_commands").fetchone()[0]) == old
        db.execute("UPDATE authorizations SET document=?", (json.dumps(old["authorizations"][0]),))
    with opened(path) as (ctl, executor):
        assert ctl.get_task(old["task"]["task_id"])["task"]["status"] == "UNKNOWN"
        assert executor.calls == [] and executor.verifications == 0


def test_upgrade_waits_for_legacy_writer_to_release_ownership(legacy_database):
    path, execute, old = legacy_database
    with closing(ExecutionOwnership(str(path))) as owner, closing(ModelStore(path)) as shared:
        assert owner.owned
        with pytest.raises(AgentError) as err:
            AgentStore(shared)
        assert (err.value.code, err.value.http_status) == ("EXECUTION_OWNER_UNAVAILABLE", 503)
        with shared._transaction() as db:
            assert dict(db.execute("SELECT name,value FROM schema_metadata")) == {"schema_version": 1, "agent_schema_version": 1}
            assert db.execute("SELECT name FROM sqlite_master WHERE name='agent_record_versions'").fetchone() is None
    with opened(path) as (ctl, executor):
        assert ctl.execute_step(*execute) == old
        assert executor.calls == []


@pytest.mark.parametrize("damage", ["missing_version", "wrong_task_id"])
def test_upgrade_rejects_unidentified_or_mismatched_agent_data(legacy_database, damage):
    path, _, _ = legacy_database
    with closing(sqlite3.connect(path)) as db, db:
        if damage == "missing_version":
            db.execute("DELETE FROM schema_metadata WHERE name='agent_schema_version'")
        else:
            db.execute("UPDATE task_steps SET task_id=?", (uid(),))
    with closing(ModelStore(path)) as shared, pytest.raises(AgentError) as err:
        AgentStore(shared)
    assert err.value.code == "STORAGE_UNAVAILABLE"
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_record_versions'").fetchone()
        assert db.execute("SELECT COUNT(*) FROM agent_commands").fetchone() == (1,)


def test_missing_v2_command_table_is_not_recreated_as_empty_history(tmp_path):
    path = tmp_path / "lost-commands.sqlite3"
    with opened(path) as (ctl, executor):
        task_id, step_id = granted(ctl)
        ctl.execute_step(uid(), task_id, step_id)
        assert len(executor.calls) == 1
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE agent_commands")
    with closing(ModelStore(path)) as shared, pytest.raises(AgentError) as err:
        AgentStore(shared)
    assert (err.value.code, err.value.http_status) == ("STORAGE_UNAVAILABLE", 503)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name='agent_commands'").fetchone() is None
        assert db.execute("SELECT COUNT(*) FROM tool_executions").fetchone() == (1,)


def test_interleaved_tasks_replay_historical_grants_and_steps_concurrently(tmp_path):
    path = tmp_path / "tasks.sqlite3"
    history = []

    with opened(path) as (ctl, executor):
        def record(method, *args):
            response = getattr(ctl, method)(*args)
            history.append((method, args, response))
            return response

        tasks = [record("create_task", uid(), goal)["task"]["task_id"] for goal in ("第一项", "第二项")]
        for value in ("开始", "完成"):
            for task_id in tasks:
                pending = record("prepare_step", uid(), task_id, "desktop.control.set_value", {"value": value})
                auth = pending["authorizations"][-1]
                allowed = record("decide_authorization", uid(), task_id, auth["authorization_id"], "grant")
                executed = record("execute_step", uid(), task_id, pending["steps"][-1]["step_id"])
                assert auth["status"] == "PENDING"
                assert allowed["authorizations"][-1]["status"] == "GRANTED"
                assert executed["authorizations"][-1]["status"] == "CONSUMED"
        for task_id in tasks:
            record("verify_task", uid(), task_id)
        assert len(executor.calls) == 4 and executor.verifications == 2
        events = [ctl.list_events(task_id) for task_id in tasks]

    with opened(path) as (ctl, executor):
        def retry(item):
            method, args, expected = item
            assert getattr(ctl, method)(*args) == expected

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(retry, history[::-1] + history))
        assert [ctl.list_events(task_id) for task_id in tasks] == events
        assert executor.calls == [] and executor.verifications == 0


@pytest.mark.parametrize("method", ["execute_step", "verify_task"])
def test_in_flight_and_settled_receipts_across_restart(tmp_path, method):
    path, interrupted = tmp_path / "active.sqlite3", tmp_path / "interrupted.sqlite3"
    with opened(path) as (ctl, executor):
        task_id, step_id = granted(ctl)
        args = (uid(), task_id)
        if method == "verify_task":
            ctl.execute_step(uid(), task_id, step_id)
        else:
            args += (step_id,)
        entered, release = Event(), Event()
        name = "verify" if method == "verify_task" else "execute"
        original = getattr(executor, name)

        def blocked(*args, **kwargs):
            outcome = original(*args, **kwargs)
            entered.set()
            assert release.wait(5)
            return outcome

        setattr(executor, name, blocked)
        submit = getattr(ctl, method)
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(submit, *args)
            try:
                assert entered.wait(5)
                reserved = ctl.get_task(task_id)
                if method == "verify_task":
                    assert reserved["task"]["active_verification_id"]
                else:
                    assert reserved["executions"][0]["status"] == "RUNNING"
                assert submit(*args) == reserved
                # Capture exactly what a new runtime would see after an abrupt exit.
                with closing(sqlite3.connect(path)) as src, closing(sqlite3.connect(interrupted)) as dst:
                    src.backup(dst)
            finally:
                release.set()
            settled = future.result(timeout=5)
        assert settled["task"]["status"] == ("COMPLETED" if method == "verify_task" else "VERIFYING")
        assert submit(*args) == settled
        assert len(executor.calls) == 1 and executor.verifications == int(method == "verify_task")

    for database, receipt in ((interrupted, reserved), (path, settled)):
        with opened(database) as (ctl, executor):
            current = ctl.get_task(task_id)
            if database == interrupted:
                assert current["task"]["status"] == "UNKNOWN"
                assert current["task"]["recovery_required"]
            assert getattr(ctl, method)(*args) == receipt
            assert ctl.get_task(task_id) == current
            assert executor.calls == [] and executor.verifications == 0


@pytest.mark.parametrize("verify", [False, True])
def test_late_evidence_and_explicit_recovery_leave_unknown_receipt_intact(tmp_path, verify):
    path = tmp_path / "late.sqlite3"
    with opened(path) as (ctl, executor):
        task_id, step_id = granted(ctl)
        command_id = uid()
        if verify:
            ctl.execute_step(uid(), task_id, step_id)
            executor.verification_outcome = {"verification_status": "UNKNOWN", "work_may_continue": True}
            unknown = ctl.verify_task(command_id, task_id)
        else:
            executor.outcome.update(status="UNKNOWN", verification_status="UNKNOWN", executed=None, work_may_continue=True)
            unknown = ctl.execute_step(command_id, task_id, step_id)
        assert unknown["task"]["status"] == "UNKNOWN"
        executor.late_callback(FakeExecutor().outcome)
        current = ctl.get_task(task_id)
        assert current != unknown and current["task"]["status"] == "UNKNOWN"
        executor.verification_outcome = FakeExecutor().verification_outcome
        completed = ctl.recover_task(uid(), task_id)
        assert completed["task"]["status"] == "COMPLETED"
        assert len(executor.calls) == 1 and executor.verifications == 1 + int(verify)

    with opened(path) as (ctl, executor):
        if verify:
            assert ctl.verify_task(command_id, task_id) == unknown
        else:
            assert ctl.execute_step(command_id, task_id, step_id) == unknown
        assert ctl.get_task(task_id) == completed
        assert executor.calls == [] and executor.verifications == 0


def test_failed_reservation_rolls_back_versions_grant_events_and_command(tmp_path):
    with opened(tmp_path / "rollback.sqlite3") as (ctl, executor):
        task_id, step_id = granted(ctl)
        before, events = ctl.get_task(task_id), ctl.list_events(task_id)
        args = (uid(), task_id, step_id)
        with ctl.store.transaction() as db:
            count = db.execute("SELECT COUNT(*) FROM agent_record_versions").fetchone()
            db.execute("CREATE TEMP TRIGGER refuse BEFORE INSERT ON agent_commands "
                       "BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END")
        with pytest.raises(AgentError) as err:
            ctl.execute_step(*args)
        assert (err.value.code, err.value.http_status) == ("STORAGE_UNAVAILABLE", 503)
        assert ctl.get_task(task_id) == before and ctl.list_events(task_id) == events
        assert executor.calls == []
        with ctl.store.transaction() as db:
            assert db.execute("SELECT COUNT(*) FROM agent_record_versions").fetchone() == count
            db.execute("DROP TRIGGER refuse")
        assert ctl.execute_step(*args)["authorizations"][0]["status"] == "CONSUMED"
        assert len(executor.calls) == 1


@pytest.mark.parametrize("method", ["execute_step", "verify_task"])
@pytest.mark.parametrize("pending", [False, True])
def test_failed_settlement_keeps_durable_reservation_without_running_again(tmp_path, method, pending):
    path = tmp_path / "failed-settlement.sqlite3"
    with opened(path) as (ctl, executor):
        task_id, step_id = granted(ctl)
        verify = method == "verify_task"
        if verify:
            ctl.execute_step(uid(), task_id, step_id)
            args = (uid(), task_id)
        else:
            args = (uid(), task_id, step_id)
        if pending:
            outcome = executor.verification_outcome if verify else executor.outcome
            outcome.update(status="UNKNOWN", verification_status="UNKNOWN", work_may_continue=True)
        with ctl.store.transaction() as db:
            db.execute("CREATE TEMP TRIGGER refuse BEFORE UPDATE ON agent_commands "
                       "BEGIN SELECT RAISE(ABORT, 'simulated settlement failure'); END")
        with pytest.raises(AgentError) as err:
            getattr(ctl, method)(*args)
        assert (err.value.code, err.value.http_status) == ("STORAGE_UNAVAILABLE", 503)
        reserved = ctl.get_task(task_id)
        if verify:
            assert reserved["task"]["active_verification_id"]
        else:
            assert reserved["executions"][0]["status"] == "RUNNING"
        assert getattr(ctl, method)(*args) == reserved
        assert len(executor.calls) == 1 and executor.verifications == int(verify)
        ctl.close()
        with closing(ExecutionOwnership(str(path))) as next_owner:
            assert next_owner.owned is not pending
    with opened(path) as (ctl, executor):
        assert ctl.get_task(task_id)["task"]["status"] == "UNKNOWN"
        assert getattr(ctl, method)(*args) == reserved
        assert executor.calls == [] and executor.verifications == 0


@pytest.mark.parametrize("damage", ["lost_version", "task_only"])
def test_missing_settled_version_does_not_fall_back_to_running_or_reexecute(tmp_path, damage):
    with opened(tmp_path / "missing.sqlite3") as (ctl, executor):
        task_id, step_id = granted(ctl)
        args = (uid(), task_id, step_id)
        settled = ctl.execute_step(*args)
        with ctl.store.transaction() as db:
            if damage == "lost_version":
                assert db.execute("DELETE FROM agent_record_versions WHERE revision=("
                                  "SELECT MAX(revision) FROM agent_record_versions WHERE kind='executions')").rowcount == 1
            else:
                db.execute("UPDATE agent_commands SET response=? WHERE command_id=?",
                           (json.dumps(settled["task"]), args[0]))
        with pytest.raises(AgentError) as err:
            ctl.execute_step(*args)
        assert (err.value.code, err.value.http_status) == ("STORAGE_UNAVAILABLE", 503)
        assert ctl.get_task(task_id) == settled
        assert len(executor.calls) == 1
