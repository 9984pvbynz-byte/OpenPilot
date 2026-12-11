"""Run the real FastAPI server with a deterministic, non-returning desktop provider."""

from contextlib import nullcontext
from threading import Event

from openpilot_runtime import __main__ as runtime_entry
from openpilot_runtime.app import create_app
from openpilot_runtime.desktop_worker import DesktopWorker


class FixtureDesktop:
    def list_windows(self, title: str | None, max_windows: int) -> dict:
        if title == "fail":
            raise RuntimeError("sensitive provider detail")
        if title == "block":
            Event().wait()
        return {"windows": [], "truncated": False}

    def inspect(self, target: dict, max_depth: int, max_nodes: int) -> dict:
        raise AssertionError("This fixture only exercises the list route")


if __name__ == "__main__":
    runtime_entry.create_app = lambda token: create_app(
        token, desktop_worker=DesktopWorker(lambda: nullcontext(FixtureDesktop()))
    )
    raise SystemExit(runtime_entry.main())
