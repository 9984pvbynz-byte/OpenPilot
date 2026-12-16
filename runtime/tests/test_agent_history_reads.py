"""Check live history reads against isolated SQLite databases and synthetic actions."""

from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

import pytest

from openpilot_runtime.agent import history
from openpilot_runtime.agent.contracts import AgentError, TaskDetail
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.tools import LIST
from openpilot_runtime.model_provider.storage import ModelStore
from test_agent_core import granted, uid
from test_agent_loop import auto, start
from test_agent_receipts import legacy_database, opened


def test_history_limit_counts_canonical_defaults_and_escaped_unicode(legacy_database, monkeypatch):
    path, execute, old = legacy_database
    task_id = execute[1]
    execution = {**old["executions"][0], "output": {"observed": "中文 🧭\n"}}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE tool_executions SET document=?", (json.dumps(execution, ensure_ascii=False),))

    with opened(path) as (ctl, executor):
        # Restart recovery marks unfinished tasks UNKNOWN. Restore the fixture's
        # VERIFYING state while retaining the recovery event sequence.
        with ctl.store.transaction() as db:
            task = ctl.store.read(db, "tasks", task_id)
            task.update(status="VERIFYING", recovery_required=False)
            ctl.store.save(db, "tasks", task)
        detail = TaskDetail.model_validate({**old, "task": task, "executions": [execution]}).model_dump(mode="json")
        assert ctl.get_task(task_id) == detail
        size = len(json.dumps(detail, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
        prepare = (uid(), task_id, LIST, {})
        monkeypatch.setattr("openpilot_runtime.agent.controller.MAX_HISTORY_BYTES", size)
        with pytest.raises(AgentError) as caught:
            ctl.prepare_step(*prepare)
        assert caught.value.code == "TASK_HISTORY_LIMIT"
        assert ctl.get_task(task_id) == detail
        monkeypatch.setattr("openpilot_runtime.agent.controller.MAX_HISTORY_BYTES", size + 1)
        prepared = ctl.prepare_step(*prepare)
        assert prepared["steps"][:-1] == detail["steps"]
        assert prepared["executions"] == [execution]
        assert ctl.prepare_step(*prepare) == prepared
        assert ctl.execute_step(*execute) == old
        assert not executor.calls


def test_live_reads_are_detached_and_follow_commits_without_task_version_changes(tmp_path):
    path = tmp_path / "reads.sqlite3"
    with opened(path) as (ctl, _), closing(ModelStore(path)) as shared:
        task_id, step_id = granted(ctl)
        execute = (uid(), task_id, step_id)
        receipt = ctl.execute_step(*execute)
        detail = ctl.get_task(task_id)
        detail["steps"][0]["verification"]["control"]["runtime_id"].append(99)
        detail["executions"][0]["output"]["observed"] = "changed by caller"
        detail["authorizations"][0]["requested_scope"]["input"].clear()
        assert ctl.get_task(task_id) == receipt

        execution_id = receipt["executions"][0]["execution_id"]
        with pytest.raises(RuntimeError, match="rollback"), ctl.store.transaction() as db:
            row = ctl.store.read(db, "tool_executions", execution_id)
            row["output"]["observed"] = "uncommitted"
            ctl.store.save(db, "tool_executions", row)
            assert ctl.store.detail(db, task_id)["executions"] == [row]
            raise RuntimeError("rollback")
        assert ctl.get_task(task_id) == receipt

        other = AgentStore(shared)
        with other.transaction() as db:
            row = other.read(db, "tool_executions", execution_id)
            row["output"]["observed"] = "committed elsewhere"
            other.save(db, "tool_executions", row)
        assert ctl.get_task(task_id) == {**receipt, "executions": [row]}
        assert ctl.execute_step(*execute) == receipt


def test_warm_cache_rejects_corrupt_live_row_but_preserves_receipt(tmp_path):
    path = tmp_path / "corrupt.sqlite3"
    with opened(path) as (ctl, executor):
        task_id, step_id = granted(ctl)
        execute = (uid(), task_id, step_id)
        receipt = ctl.execute_step(*execute)
        assert ctl.get_task(task_id) == receipt
        execution = receipt["executions"][0]
        # Valid JSON with the same identifiers, but an invalid contract. Change
        # only the live row, leaving task.version and the command revision intact.
        with closing(sqlite3.connect(path)) as db, db:
            invalid = {**execution, "verification_status": "BROKEN"}
            db.execute("UPDATE tool_executions SET document=? WHERE execution_id=?",
                       (json.dumps(invalid), execution["execution_id"]))
        for read in (ctl.get_task, ctl.list_executions):
            with pytest.raises(AgentError) as caught:
                read(task_id)
            assert (caught.value.code, caught.value.http_status) == ("STORAGE_UNAVAILABLE", 503)
        assert ctl.execute_step(*execute) == receipt
        assert len(executor.calls) == 1


def test_lru_eviction_and_oversized_bypass_preserve_canonical_copies(tmp_path):
    with opened(tmp_path / "cache.sqlite3") as (ctl, _):
        task_id, step_id = granted(ctl)
        execution = ctl.execute_step(uid(), task_id, step_id)["executions"][0]

    cache = history.DocumentCache(max_entries=2, max_bytes=16_384)
    labels = ["甲", "乙", "丙", "🧭" * 5000]
    records = [{**execution, "output": {"nested": [label]}} for label in labels]
    raw = [json.dumps(record, ensure_ascii=False) for record in records]
    # Refresh 0 before inserting 2: evict 1, not 0. Both reads of oversized
    # record 3 must miss without displacing 0. Observe validation, not timing.
    order = [0, 1, 0, 2, 0, 3, 3, 0, 1]
    with patch.object(history, "normalize", wraps=history.normalize) as normalize:
        rows = history.HistoryRows(cache.canonical("tool_executions", raw[i]) for i in order)
        assert [call.args[1] for call in normalize.call_args_list] == [raw[i] for i in (0, 1, 2, 3, 3, 1)]
    expected = [records[i] for i in order]
    assert rows.encoded() == json.dumps(expected, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    rows[0]["output"]["nested"].clear()
    rows.unpack()[5]["output"]["nested"].clear()
    assert rows.unpack() == expected


@pytest.mark.parametrize("collection,unrelated", [
    ("authorizations", {"task_steps", "tool_executions"}),
    ("executions", {"task_steps"}),  # May check for expired grants.
])
def test_list_reads_only_needed_history_and_expires_auto_grants(auto, collection, unrelated):
    ctl, desktop = auto
    ctl.loop.wake = lambda _: None
    task_id = start(ctl)
    ctl.loop._advance(task_id)
    pending = ctl.store.get_task(task_id)
    assert pending["task"]["status"] == "AWAITING_CONFIRMATION"
    reads = set()

    def trace(action, table, column, database, trigger):
        if action == sqlite3.SQLITE_READ and column == "document":
            reads.add(table)
        return sqlite3.SQLITE_OK

    with ctl.store.transaction() as db:
        grant = pending["authorizations"][-1]
        grant["expires_at"] = "2000-01-01T00:00:00+00:00"
        ctl.store.save(db, "authorizations", grant)
    db.set_authorizer(trace)
    try:
        rows = getattr(ctl, f"list_{collection}")(task_id)
    finally:
        db.set_authorizer(None)
    current = ctl.store.get_task(task_id)
    assert rows == current[collection]
    assert current["task"]["status"] == "CANCELLED"
    assert current["authorizations"][-1]["status"] == "EXPIRED"
    assert desktop.calls == 0
    assert reads.isdisjoint(unrelated)
