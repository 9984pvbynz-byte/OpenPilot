"""Serialize fixed desktop capabilities on one COM thread, outside the HTTP loop."""

from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import AbstractContextManager
from dataclasses import dataclass
import logging
from threading import Condition, Thread
from typing import Any, Literal, Protocol, get_args

from .desktop_activity import DesktopActivity
from .windows_uia import DesktopError, WindowsUIA

LOGGER = logging.getLogger(__name__)
Operation = Literal["list", "inspect", "capabilities", "invoke", "set-value", "compare-values", "read-text", "quote-text",
                    "open-app", "verify-app"]
_OPERATIONS = frozenset(get_args(Operation))
_ACTION_OPERATIONS = frozenset(("invoke", "set-value", "open-app"))
_MAX_ACTION_IDS = 4096


class DesktopBackend(Protocol):
    def open_app(self, app_id: str, *, before_launch: Callable[[Callable[[], None]], None],
                 input_stamp: int | None = None) -> dict[str, Any]: ...

    def verify_app(self, app_id: str) -> dict[str, Any]: ...

    def list_windows(self, title: str | None, max_windows: int) -> dict[str, Any]: ...

    def inspect(self, target: dict[str, Any], max_depth: int, max_nodes: int) -> dict[str, Any]: ...

    def capabilities(self, target: dict[str, Any], control: dict[str, Any]) -> dict[str, Any]: ...

    def compare_values(self, left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]: ...

    def read_text(self, source: dict[str, Any], start: int, digest: str | None) -> dict[str, Any]: ...

    def quote_text(self, sources: list[dict[str, Any]], source_index: int, quote_start: int,
                   quote: str) -> dict[str, Any]: ...

    def invoke(self, target: dict[str, Any], control: dict[str, Any], verification: dict[str, Any] | None,
               *, precondition: dict[str, Any] | None = None, input_stamp: int | None = None) -> dict[str, Any]: ...

    def set_value(self, target: dict[str, Any], control: dict[str, Any], value: str,
                  *, precondition: dict[str, Any] | None = None, input_stamp: int | None = None) -> dict[str, Any]: ...


@dataclass
class Job:
    request_id: str
    operation: Operation
    arguments: dict[str, Any]
    result: Future[dict[str, Any] | DesktopError]


class DesktopWorker:
    """At most one accepted job (running or starting), with no backlog or replacement thread."""

    def __init__(
        self, backend_factory: Callable[[], AbstractContextManager[DesktopBackend]] = WindowsUIA
    ) -> None:
        self._backend_factory = backend_factory
        # Synthetic backends have no relationship with the user's Windows session.
        self.activity = DesktopActivity() if backend_factory is WindowsUIA else None
        self._condition = Condition()
        self._thread: Thread | None = None
        self._active: Job | None = None
        self._recent_ids: deque[str] = deque(maxlen=128)
        # Side effects cannot become replayable when discovery evicts a recent ID.
        # Refuse further actions when full; never evict an accepted action in-session.
        self._action_ids: set[str] = set()
        self._closed = False
        self._interrupt_inspect: Callable[[], None] | None = None
        self._unavailable: tuple[str, int, str] | None = None

    def submit(
        self, request_id: str, operation: Operation, arguments: dict[str, Any]
    ) -> Future[dict[str, Any] | DesktopError]:
        with self._condition:
            if operation not in _OPERATIONS:
                raise DesktopError("INVALID_OPERATION", 422, "Unknown desktop operation.")
            if self._closed:
                raise DesktopError("UIA_STOPPING", 503, "Desktop discovery is shutting down.")
            if request_id in self._recent_ids or request_id in self._action_ids:
                raise DesktopError(
                    "DUPLICATE_REQUEST", 409,
                    "This request ID was already accepted. Read the current state; do not automatically repeat an action.",
                    uncertain=request_id in self._action_ids or operation in _ACTION_OPERATIONS,
                )
            if self._unavailable is not None:
                raise DesktopError(*self._unavailable)
            if self._active is not None:
                raise DesktopError("UIA_BUSY", 503, "A desktop discovery request is still running.")
            if operation in _ACTION_OPERATIONS and len(self._action_ids) >= _MAX_ACTION_IDS:
                raise DesktopError("ACTION_LIMIT_REACHED", 503, "This session's action request limit has been reached.")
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
            if operation in _ACTION_OPERATIONS:
                self._action_ids.add(request_id)
            self._condition.notify()
            return job.result

    def _run(self) -> None:
        try:
            with self._backend_factory() as backend:
                # Only a process handle crosses threads. COM objects stay here.
                if isinstance(backend, WindowsUIA) and backend.native_inspector is not None:
                    with self._condition:
                        self._interrupt_inspect = backend.native_inspector.interrupt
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
                        elif job.operation == "inspect":
                            result = backend.inspect(**job.arguments)
                        elif job.operation == "capabilities":
                            result = backend.capabilities(**job.arguments)
                        elif job.operation == "compare-values":
                            result = backend.compare_values(**job.arguments)
                        elif job.operation == "read-text":
                            result = backend.read_text(**job.arguments)
                        elif job.operation == "quote-text":
                            result = backend.quote_text(**job.arguments)
                        elif job.operation == "open-app":
                            result = backend.open_app(**job.arguments)
                        elif job.operation == "verify-app":
                            result = backend.verify_app(**job.arguments)
                        elif job.operation == "invoke":
                            result = backend.invoke(**job.arguments)
                        elif job.operation == "set-value":
                            result = backend.set_value(**job.arguments)
                        else:
                            raise DesktopError("INVALID_OPERATION", 422, "Unknown desktop operation.")
                    except DesktopError as exc:
                        # Do not send tracebacks retaining COM frames to another thread.
                        result = DesktopError(exc.code, exc.http_status, str(exc), uncertain=exc.uncertain)
                    except Exception as exc:
                        LOGGER.warning("Desktop discovery failed (%s)", type(exc).__name__)
                        result = DesktopError(
                            "UIA_FAILED", 502, "Windows could not complete the desktop request.",
                            uncertain=job.operation in _ACTION_OPERATIONS,
                        )
                    if job.operation in _ACTION_OPERATIONS:
                        state = result.code if isinstance(result, DesktopError) else result.get("verification_status", "RETURNED")
                        LOGGER.info("UIA request_id=%s operation=%s result=%s", job.request_id, job.operation, state)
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
            interrupt = self._interrupt_inspect if self._active and self._active.operation == "inspect" else None
        if interrupt is not None:
            interrupt()
        if thread is not None:
            thread.join(timeout=0.25)
            if thread.is_alive():
                LOGGER.warning("UIA thread still running at Runtime shutdown deadline")
