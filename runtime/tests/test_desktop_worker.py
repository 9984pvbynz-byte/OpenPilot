from threading import Event, get_ident
from contextlib import nullcontext
from uuid import uuid4

import pytest

from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.windows_uia import DesktopError


def test_worker_reuses_one_thread_and_releases_it_after_the_provider_returns() -> None:
    entered = Event()
    release = Event()
    owner = get_ident()
    calls: list[tuple[str, int]] = []

    class Desktop:
        def __enter__(self):
            calls.append(("initialize", get_ident()))
            return self

        def __exit__(self, *_):
            calls.append(("release", get_ident()))

        def list_windows(self, title, max_windows):
            calls.append(("list", get_ident()))
            entered.set()
            assert release.wait(3)
            return {"windows": [], "truncated": False}

        def inspect(self, target, max_depth, max_nodes):
            calls.append(("inspect", get_ident()))
            raise DesktopError("WINDOW_NOT_FOUND", 404, "No such target.")

    worker = DesktopWorker(Desktop)
    request_id = str(uuid4())
    pending = worker.submit(request_id, "list", {"title": None, "max_windows": 100})
    try:
        assert entered.wait(3)
        with pytest.raises(DesktopError, match="still running") as busy:
            worker.submit(str(uuid4()), "list", {"title": None, "max_windows": 100})
        assert busy.value.code == "UIA_BUSY"
        with pytest.raises(DesktopError) as duplicate:
            worker.submit(request_id, "inspect", {})
        assert duplicate.value.code == "DUPLICATE_REQUEST"
        release.set()
        assert pending.result(timeout=3) == {"windows": [], "truncated": False}
        error = worker.submit(str(uuid4()), "inspect", {
            "target": {"title": "missing"}, "max_depth": 4, "max_nodes": 50,
        }).result(timeout=3)
        assert isinstance(error, DesktopError)
        assert error.code == "WINDOW_NOT_FOUND" and error.__traceback__ is None
    finally:
        release.set()
        worker.close()

    assert [step for step, _ in calls] == ["initialize", "list", "inspect", "release"]
    assert len({thread for _, thread in calls}) == 1 and calls[0][1] != owner


def test_action_id_survives_read_cache_eviction_and_session_limit_refuses_new_actions(monkeypatch):
    import openpilot_runtime.desktop_worker as worker_module

    monkeypatch.setattr(worker_module, "_MAX_ACTION_IDS", 2)

    class Desktop:
        calls = 0

        def invoke(self, **arguments):
            self.calls += 1
            return {"verification_status": "UNKNOWN"}

        def list_windows(self, **arguments):
            return {"windows": [], "truncated": False}

    backend = Desktop()
    worker = DesktopWorker(lambda: nullcontext(backend))
    action_id = str(uuid4())
    try:
        worker.submit(action_id, "invoke", {}).result(timeout=3)
        for _ in range(130):
            worker.submit(str(uuid4()), "list", {}).result(timeout=3)
        with pytest.raises(DesktopError) as duplicate:
            worker.submit(action_id, "invoke", {})
        assert duplicate.value.code == "DUPLICATE_REQUEST" and duplicate.value.uncertain is True
        worker.submit(str(uuid4()), "invoke", {}).result(timeout=3)
        with pytest.raises(DesktopError) as full:
            worker.submit(str(uuid4()), "invoke", {})
        assert full.value.code == "ACTION_LIMIT_REACHED" and full.value.uncertain is False
        assert backend.calls == 2
        assert worker.submit(str(uuid4()), "list", {}).result(timeout=3)["windows"] == []
    finally:
        worker.close()


def test_worker_rejects_arbitrary_operation_names_without_dispatching_backend():
    worker = DesktopWorker(lambda: pytest.fail("Unknown operation must not initialize a backend"))
    try:
        with pytest.raises(DesktopError) as failure:
            worker.submit(str(uuid4()), "__getattribute__", {})
        assert failure.value.code == "INVALID_OPERATION"
    finally:
        worker.close()
