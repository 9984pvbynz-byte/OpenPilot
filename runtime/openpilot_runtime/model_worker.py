"""Bounded model I/O, independent of the UIA COM thread and HTTP event loop."""

from collections.abc import Callable
from concurrent.futures import Future
from threading import Lock, Thread
from typing import Any

from .model_provider.contracts import ModelProviderError


class ModelWorker:
    """No queue or retries; blocked network I/O cannot keep the Runtime alive."""

    def __init__(self, maximum: int = 4) -> None:
        self._maximum = maximum
        self._active: set[Future[Any]] = set()
        self._lock = Lock()
        self._closed = False

    def submit(self, operation: Callable[[], Any]) -> Future[Any]:
        with self._lock:
            if self._closed:
                raise ModelProviderError("MODEL_STOPPING", "Model services are stopping.")
            if len(self._active) >= self._maximum:
                raise ModelProviderError("MODEL_BUSY", "The model request limit has been reached.")
            result: Future[Any] = Future()
            result.set_running_or_notify_cancel()
            self._active.add(result)

        def run() -> None:
            try:
                value = operation()
            except ModelProviderError as error:
                # Copy safe diagnostics; don't retain provider traceback frames or secrets.
                value = ModelProviderError(error.code, "Model request failed.", error.retry_after_seconds)
            except Exception:
                value = ModelProviderError("MODEL_INTERNAL_ERROR", "Model request failed.")
            with self._lock:
                self._active.discard(result)
                if not result.done():
                    result.set_result(value)

        try:
            Thread(target=run, name="model-io", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._active.discard(result)
            raise ModelProviderError("MODEL_UNAVAILABLE", "Model request could not start.") from None
        return result

    def close(self) -> bool:
        with self._lock:
            self._closed = True
            for result in self._active:
                if not result.done():
                    result.set_result(ModelProviderError("MODEL_STOPPING", "Model services are stopping."))
            return bool(self._active)
