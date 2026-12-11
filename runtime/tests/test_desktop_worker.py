from threading import Event, get_ident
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
