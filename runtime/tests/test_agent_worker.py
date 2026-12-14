from threading import Event

import pytest

from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent_worker import AgentWorker


def test_blocked_command_does_not_queue_or_prevent_close():
    worker = AgentWorker(maximum=1)
    entered, finish = Event(), Event()
    def blocked():
        entered.set()
        finish.wait(5)
        return "late"
    try:
        future = worker.submit(blocked)
        assert entered.wait(1)
        with pytest.raises(AgentError) as busy:
            worker.submit(lambda: "must not execute")
        assert busy.value.code == "AGENT_BUSY"
        assert worker.close()
        assert future.result(timeout=1).code == "AGENT_STOPPING"
        with pytest.raises(AgentError) as stopping:
            worker.submit(lambda: None)
        assert stopping.value.code == "AGENT_STOPPING"
    finally:
        finish.set()


def test_command_failures_never_return_tracebacks_or_private_provider_details():
    worker = AgentWorker()
    try:
        def unsafe():
            raise RuntimeError("private-runtime-fixture-detail")
        error = worker.submit(unsafe).result(timeout=1)
        assert error.code == "AGENT_INTERNAL_ERROR"
        assert "private" not in str(error) and error.__traceback__ is None
    finally:
        worker.close()
