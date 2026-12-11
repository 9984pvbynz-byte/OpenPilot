"""Serialize desktop reads on one owned thread, isolated from the HTTP event loop."""

from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import AbstractContextManager
from dataclasses import dataclass
import logging
from threading import Condition, Thread
from typing import Any, Literal, Protocol

from .windows_uia import DesktopError, WindowsUIA

LOGGER = logging.getLogger(__name__)


class DesktopBackend(Protocol):
    def list_windows(self, title: str | None, max_windows: int) -> dict[str, Any]: ...

    def inspect(self, target: dict[str, Any], max_depth: int, max_nodes: int) -> dict[str, Any]: ...


@dataclass
class Job:
    request_id: str
    operation: Literal["list", "inspect"]
    arguments: dict[str, Any]
    result: Future[dict[str, Any] | DesktopError]


class DesktopWorker:
    """At most one accepted job (running or starting), with no backlog or replacement thread."""

    def __init__(
        self, backend_factory: Callable[[], AbstractContextManager[DesktopBackend]] = WindowsUIA
    ) -> None:
        self._backend_factory = backend_factory
        self._condition = Condition()
        self._thread: Thread | None = None
        self._active: Job | None = None
        self._recent_ids: deque[str] = deque(maxlen=128)
        self._closed = False
        self._unavailable: tuple[str, int, str] | None = None

    def submit(
        self, request_id: str, operation: Literal["list", "inspect"], arguments: dict[str, Any]
    ) -> Future[dict[str, Any] | DesktopError]:
        with self._condition:
            if self._closed:
                raise DesktopError("UIA_STOPPING", 503, "Desktop discovery is shutting down.")
            if request_id in self._recent_ids:
                raise DesktopError("DUPLICATE_REQUEST", 409, "This request ID was already accepted.")
            if self._unavailable is not None:
                raise DesktopError(*self._unavailable)
            if self._active is not None:
                raise DesktopError("UIA_BUSY", 503, "A desktop discovery request is still running.")
            if self._thread is None:
                # A blocked native call cannot be killed safely from Python. A daemon thread
                # lets the owned Runtime process exit if the provider never returns.
                thread = Thread(target=self._run, name="desktop-uia", daemon=True)
                try:
                    thread.start()
                except RuntimeError as exc:
                    raise DesktopError("UIA_UNAVAILABLE", 503, "Could not start the desktop discovery worker.") from exc
                self._thread = thread
            job = Job(request_id, operation, arguments, Future())
            self._active = job
            self._recent_ids.append(request_id)
            self._condition.notify()
            return job.result

    def _run(self) -> None:
        try:
            with self._backend_factory() as backend:
                while True:
                    with self._condition:
                        self._condition.wait_for(lambda: self._closed or self._active is not None)
                        job = self._active
                        if self._closed:
                            if job is not None:
                                self._active = None
                                job.result.set_result(
                                    DesktopError("UIA_STOPPING", 503, "Desktop discovery is shutting down.")
                                )
                            return
                    assert job is not None
                    try:
                        if job.operation == "list":
                            result = backend.list_windows(**job.arguments)
                        else:
                            result = backend.inspect(**job.arguments)
                    except DesktopError as exc:
                        # Do not send tracebacks retaining COM frames to another thread.
                        result = DesktopError(exc.code, exc.http_status, str(exc))
                    except Exception as exc:
                        LOGGER.warning("Desktop discovery failed (%s)", type(exc).__name__)
                        result = DesktopError("UIA_FAILED", 502, "Windows could not complete desktop discovery.")
                    with self._condition:
                        self._active = None
                        job.result.set_result(result)
        except Exception as exc:
            LOGGER.warning("UIA worker could not run (%s)", type(exc).__name__)
            reason = (exc.code, exc.http_status, str(exc)) if isinstance(exc, DesktopError) else (
                "UIA_UNAVAILABLE", 503, "Windows UI Automation could not be initialized."
            )
            with self._condition:
                self._unavailable = reason
                if self._active is not None:
                    self._active.result.set_result(DesktopError(*reason))
                    self._active = None

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=0.25)
            if thread.is_alive():
                LOGGER.warning("UIA thread still running at Runtime shutdown deadline")
