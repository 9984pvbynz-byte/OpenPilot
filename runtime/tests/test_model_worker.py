"""Blocked model work must not queue, retry, or delay Runtime shutdown."""

from threading import Event

import pytest

from openpilot_runtime.model_provider import ModelProviderError
from openpilot_runtime.model_worker import ModelWorker


def test_timeout_does_not_free_a_running_slot_or_permit_duplicate_work():
    worker = ModelWorker(maximum=1)
    entered, release = Event(), Event()
    calls = []

    def blocked():
        calls.append(1)
        entered.set()
        release.wait(5)
        return "completed"

    try:
        result = worker.submit(blocked)
        assert entered.wait(2)
        assert result.cancel() is False
        with pytest.raises(TimeoutError):
            result.result(timeout=0.01)
        with pytest.raises(ModelProviderError) as busy:
            worker.submit(lambda: calls.append(2))
        assert busy.value.code == "MODEL_BUSY" and calls == [1]
        release.set()
        assert result.result(timeout=2) == "completed"
        assert worker.submit(lambda: "next").result(timeout=2) == "next"
    finally:
        release.set()
        worker.close()


def test_close_finishes_waiters_without_waiting_for_blocked_native_work():
    worker = ModelWorker(maximum=1)
    release, entered = Event(), Event()

    def blocked():
        entered.set()
        release.wait(5)

    try:
        result = worker.submit(blocked)
        assert entered.wait(2)
        worker.close()
        assert result.result(timeout=0.1).code == "MODEL_STOPPING"
        with pytest.raises(ModelProviderError) as closed:
            worker.submit(lambda: None)
        assert closed.value.code == "MODEL_STOPPING"
        worker.close()
    finally:
        release.set()


@pytest.mark.parametrize("known", [False, True])
def test_failures_do_not_retain_sensitive_exception_messages_or_tracebacks(known):
    worker = ModelWorker()

    def failure():
        if known:
            raise ModelProviderError("PROVIDER_RATE_LIMITED", "private upstream key", 3)
        raise RuntimeError("private upstream key")

    try:
        result = worker.submit(failure).result(timeout=2)
        assert result.code == ("PROVIDER_RATE_LIMITED" if known else "MODEL_INTERNAL_ERROR")
        assert result.retry_after_seconds == (3 if known else None)
        assert "private" not in str(result)
        assert result.__traceback__ is None
    finally:
        worker.close()
