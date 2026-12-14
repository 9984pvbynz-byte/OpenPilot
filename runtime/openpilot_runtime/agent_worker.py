"""Bounded daemon commands; neither SQLite nor native UIA waits run on ASGI."""

from collections.abc import Callable
from concurrent.futures import Future
from threading import Lock, Thread
from typing import Any

from .agent.contracts import AgentError


class AgentWorker:
    def __init__(self, maximum: int = 8):
        self._maximum = maximum
        self._active: set[Future] = set()
        self._lock = Lock()
        self._closed = False

    def submit(self, command: Callable[[], Any]) -> Future:
        with self._lock:
            if self._closed:
                raise AgentError("AGENT_STOPPING", "Agent services are stopping.", 503)
            if len(self._active) >= self._maximum:
                raise AgentError("AGENT_BUSY", "Agent command capacity has been reached.", 503)
            future = Future()
            future.set_running_or_notify_cancel()
            self._active.add(future)

        def run():
            try:
                value = command()
            except AgentError as error:
                value = AgentError(error.code, str(error), error.http_status)
            except Exception:
                value = AgentError("AGENT_INTERNAL_ERROR", "The Agent command could not be completed.", 500)
            with self._lock:
                self._active.discard(future)
                if not future.done():
                    future.set_result(value)

        try:
            Thread(target=run, name="agent-command", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._active.discard(future)
            raise AgentError("AGENT_UNAVAILABLE", "Agent command could not start.", 503) from None
        return future

    def close(self) -> bool:
        with self._lock:
            self._closed = True
            for future in self._active:
                if not future.done():
                    future.set_result(AgentError("AGENT_STOPPING", "Agent services are stopping.", 503))
            return bool(self._active)
