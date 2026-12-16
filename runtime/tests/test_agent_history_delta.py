"""Write-through history views must agree with the SQLite snapshot, including rollback."""

import json
from unittest.mock import patch

import pytest

from openpilot_runtime.agent.contracts import AgentError, ToolExecution
from openpilot_runtime.agent.history import LiveHistory
from test_agent_core import granted, uid
from test_agent_receipts import opened


@pytest.fixture
def warm(tmp_path):
    with opened(tmp_path / "delta.sqlite3") as (ctl, _):
        task_id, step_id = granted(ctl)
        ctl.execute_step(uid(), task_id, step_id)
        yield ctl, task_id, ctl.get_task(task_id)


def test_append_and_replace_match_sql_without_rescanning_or_mutating_old_views(warm):
    ctl, task_id, initial = warm
    store = ctl.store
    with store.transaction() as db:
        original = store.snapshot(db, task_id)["executions"]
    first = original[0]
    second = {**first, "execution_id": uid(), "request_id": uid(), "output": {"observed": "中文 🧭"}}
    del second["work_may_continue"]  # A stored default need not be explicit.
    replaced = {**first, "output": {"observed": "changed"}}
    with patch.object(store, "_load_history", wraps=store._load_history) as scan:
        for execution in (second, replaced, replaced):
            with store.transaction() as db:
                store.save(db, "tool_executions", execution)
                rows = store.snapshot(db, task_id)["executions"]
                expected = [ToolExecution.model_validate(r).model_dump(mode="json")
                            for r in store.records(db, "tool_executions", task_id)]
                encoded = json.dumps(expected, sort_keys=True, separators=(",", ":"))
                assert rows.encoded() == encoded
                assert rows.content_bytes() == len(encoded) - 2
        assert ctl.get_task(task_id) == {**initial, "executions": expected}
        scan.assert_not_called()
    assert original.unpack() == initial["executions"]


def test_moving_earlier_row_between_warm_tasks_preserves_sql_order(warm):
    ctl, task_id, initial = warm
    other_id, other_step = granted(ctl)
    other = ctl.execute_step(uid(), other_id, other_step)
    moved = {**initial["executions"][0], "task_id": other_id, "step_id": other_step}
    with ctl.store.transaction() as db:
        ctl.store.save(db, "tool_executions", moved)
    assert ctl.get_task(task_id)["executions"] == []
    assert ctl.get_task(other_id)["executions"] == [moved, *other["executions"]]


@pytest.mark.parametrize("reuse_revision", [True, False])
def test_rollback_to_savepoint_with_or_without_new_revision(warm, reuse_revision):
    ctl, task_id, initial = warm
    store = ctl.store
    temporary = {**initial["executions"][0], "output": {"observed": "temporary"}}
    with store.transaction() as db:
        db.execute("SAVEPOINT prior")
        store.save(db, "tool_executions", temporary)
        assert store.detail(db, task_id)["executions"] == [temporary]
        db.execute("ROLLBACK TO prior")
        if reuse_revision:
            grant = {**initial["authorizations"][0], "granted_scope": {"changed": True}}
            store.save(db, "authorizations", grant)
            initial = {**initial, "authorizations": [grant]}
            assert store.detail(db, task_id) == initial
        db.execute("RELEASE prior")
    assert ctl.get_task(task_id) == initial


def test_direct_sql_cannot_seed_stale_cache_after_savepoint_rollback(warm):
    ctl, task_id, initial = warm
    store = ctl.store
    changed = {**initial["executions"][0], "output": {"observed": "temporary"}}
    with store.transaction() as db:
        db.execute("SAVEPOINT prior")
        db.execute("UPDATE tool_executions SET document=?", (json.dumps(changed),))
        assert store.detail(db, task_id)["executions"] == [changed]
        db.execute("ROLLBACK TO prior")
        assert store.detail(db, task_id) == initial
    assert ctl.get_task(task_id) == initial


def test_shared_transaction_changes_are_visible_only_on_commit(warm):
    ctl, task_id, initial = warm
    store = ctl.store
    changed = {**initial["executions"][0], "output": {"observed": "changed"}}
    with pytest.raises(RuntimeError, match="rollback"), store.shared._transaction() as db:
        store.save(db, "tool_executions", changed)
        raise RuntimeError("rollback")
    assert ctl.get_task(task_id) == initial
    with store.shared._transaction() as db:
        db.execute("UPDATE tool_executions SET document=?", (json.dumps(changed),))
    assert ctl.get_task(task_id) == {**initial, "executions": [changed]}


def test_deferred_commit_failure_discards_provisional_views(warm):
    ctl, task_id, initial = warm
    store = ctl.store
    invalid = {**initial["executions"][0], "step_id": uid()}
    with pytest.raises(AgentError) as error, store.transaction() as db:
        db.execute("PRAGMA defer_foreign_keys = ON")
        store.save(db, "tool_executions", invalid)
        assert store.detail(db, task_id)["executions"] == [invalid]
    assert error.value.code == "STORAGE_UNAVAILABLE"
    assert ctl.get_task(task_id) == initial


def test_eviction_and_oversize_bypass_never_reuse_an_older_view(warm):
    ctl, task_id, initial = warm
    store = ctl.store
    first = initial["executions"][0]
    oversized = {**first, "output": {"observed": "🧭" * 2048}}
    store._live = LiveHistory(max_bytes=4096, max_entries=1)
    with store.transaction() as db, patch.object(store, "_load_history", wraps=store._load_history) as scan:
        for table, kind in (("tool_executions", "executions"), ("task_steps", "steps"),
                            ("tool_executions", "executions")):
            assert store.history_rows(db, table, task_id).unpack() == initial[kind]
        assert scan.call_count == 3
        store.save(db, "tool_executions", oversized)
        for _ in range(2):
            assert store.history_rows(db, "tool_executions", task_id).unpack() == [oversized]
        assert scan.call_count == 5
        store.save(db, "tool_executions", first)
        for _ in range(2):
            assert store.history_rows(db, "tool_executions", task_id).unpack() == [first]
        assert scan.call_count == 6
