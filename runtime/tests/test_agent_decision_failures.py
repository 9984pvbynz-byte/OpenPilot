"""Decision failures must not orphan a reservation or bypass an intervening command."""

from unittest.mock import Mock

import pytest

from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.tools import SET_VALUE
from test_agent_loop import auto, uid


@pytest.fixture
def task(auto):
    ctl, desktop = auto
    ctl.loop.wake = lambda _: None  # Drive the real loop synchronously at precise boundaries.
    tid = ctl.create_task(uid(), "expected", mode="auto", access="full")["task"]["task_id"]
    return ctl, desktop, tid


@pytest.mark.parametrize("fault", ["exception", "false_completion"])
@pytest.mark.parametrize("mismatch", [True, False])
def test_invalid_decision_settles_verification_without_promoting_readback(task, mismatch, fault):
    ctl, desktop, tid = task
    verify = ctl.executor.verify

    def readback(*args, **kwargs):
        if mismatch:
            desktop.value = "changed after write"
        outcome = verify(*args, **kwargs)
        if not mismatch and fault == "false_completion":
            ctl.pause_task(uid(), tid)  # A match is not permission to ignore a pending pause.
        return outcome

    ctl.executor.verify = Mock(side_effect=readback)
    decision = Mock(return_value="COMPLETED")
    if fault == "exception":
        decision.side_effect = AgentError("AGENT_CORE_INVALID", "Injected decision failure", 503)
    ctl.core.verification_target = decision
    ctl.loop._advance(tid)
    result = ctl.get_task(tid)
    current = result["task"]
    assert current["active_verification_id"] is None
    assert current["status"] == ("FAILED" if mismatch else "UNKNOWN")
    assert current["recovery_required"] is (not mismatch)
    assert current["result"]["verification_status"] == current["status"]
    if not mismatch:
        assert current["error"]["code"] == "AGENT_CORE_INVALID"
    events = ctl.list_events(tid)
    assert not any(e["type"] == "task.completed" for e in events)
    started, = (e for e in events if e["type"] == "verification.started")
    assert ctl.verify_task(started["correlation_id"], tid) == result
    ctl.executor.verify.assert_called_once()
    assert desktop.calls == 1


@pytest.mark.parametrize("action,status,grant", [
    ("expire", "CANCELLED", "EXPIRED"),
    ("pause", "PAUSED", "GRANTED"),
    ("cancel", "CANCELLED", "REVOKED"),
])
def test_returned_preparation_cannot_authorize_a_stale_write(task, action, status, grant):
    ctl, desktop, tid = task
    prepare = ctl.prepare_step

    def intervene(*args, **kwargs):
        receipt = prepare(*args, **kwargs)
        if receipt["steps"][-1]["tool_id"] == SET_VALUE:
            if action == "expire":
                with ctl.store.transaction() as db:
                    auth = ctl.store.read(db, "authorizations", receipt["steps"][-1]["authorization_id"])
                    auth["expires_at"] = "2000-01-01T00:00:00+00:00"
                    ctl.store.save(db, "authorizations", auth)
            elif action == "pause":
                ctl.pause_task(uid(), tid)
            else:
                ctl.cancel_task(uid(), tid)
        return receipt  # The original GRANTED snapshot is stale before the next turn.

    ctl.prepare_step = intervene
    ctl.loop._advance(tid)
    result = ctl.store.get_task(tid)  # Bypass the public refresh that can itself expire a grant.
    assert result["task"]["status"] == status
    assert result["authorizations"][-1]["status"] == grant
    assert result["steps"][-1]["execution_id"] is None
    assert desktop.calls == 0
    if action == "pause":
        ctl.resume_task(uid(), tid)
        ctl.loop._advance(tid)
        assert ctl.get_task(tid)["task"]["status"] == "COMPLETED"
        assert desktop.calls == 1
