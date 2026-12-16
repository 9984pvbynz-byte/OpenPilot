"""Experimental read-only UIA bridge. One serialized request, no automatic retries."""

import ctypes as c
from ctypes import wintypes as w
import json
import logging
import os
from pathlib import Path
import subprocess
from threading import Event, Timer
from typing import Any

from .windows_uia import DesktopError, _bind

LOGGER = logging.getLogger(__name__)
_COMMAND = (Path(__file__).resolve().parents[2] / "native/uia/target/release/openpilot-uia.exe",)
_MAX_LINE = 4 * 1024 * 1024
# This is a last-resort worker deadline, separate from the HTTP/Agent wait (<=10s).
_DEADLINE = 15.0


class _BasicLimits(c.Structure):
    _fields_ = [
        ("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
        ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t),
        ("active_processes", w.DWORD), ("affinity", c.c_size_t),
        ("priority", w.DWORD), ("scheduling", w.DWORD),
    ]


class _ExtendedLimits(c.Structure):
    _fields_ = [("basic", _BasicLimits), ("io_counters", c.c_uint64 * 6), ("memory_limits", c.c_size_t * 4)]


class _Job:
    """Non-inheritable Windows job. The kernel closes it even on Runtime crash."""

    def __init__(self):
        kernel = c.WinDLL("kernel32", use_last_error=True)
        create = _bind(kernel, "CreateJobObjectW", (c.c_void_p, w.LPCWSTR), w.HANDLE)
        configure = _bind(kernel, "SetInformationJobObject", (w.HANDLE, c.c_int, c.c_void_p, w.DWORD), w.BOOL)
        self._assign = _bind(kernel, "AssignProcessToJobObject", (w.HANDLE, w.HANDLE), w.BOOL)
        self._close = _bind(kernel, "CloseHandle", (w.HANDLE,), w.BOOL)
        self.handle = create(None, None)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not configure(self.handle, 9, c.byref(limits), c.sizeof(limits)):
            error = c.WinError(c.get_last_error())
            self.close()
            raise error

    def assign(self, process: subprocess.Popen) -> None:
        # Use CPython's original process handle, never reopen by a possibly reused PID.
        if not self._assign(self.handle, int(process._handle)):
            raise c.WinError(c.get_last_error())

    def close(self) -> None:
        if self.handle:
            self._close(self.handle)
            self.handle = None


def _kill(process: subprocess.Popen) -> None:
    try:
        process.kill()
    except OSError:
        LOGGER.warning("Native inspector termination could not be confirmed")


def _validate(reply: dict, window: dict, depth: int, nodes: int) -> dict:
    # Reuse the existing strict control tree contract; never accept a window
    # supplied by the helper in place of the one selected by Python.
    from .agent.tools import _InspectOutput

    if not isinstance(reply, dict) or set(reply) != {"data"}:
        raise ValueError()
    if not isinstance(reply["data"], dict) or "window" in reply["data"]:
        raise ValueError()
    result = _InspectOutput.model_validate({"window": window, **reply["data"]})
    if result.node_count > nodes:
        raise ValueError()
    pending = [(result.root, 0)]
    while pending:
        item, level = pending.pop()
        if level > depth or "runtime_id" not in item.model_fields_set:
            raise ValueError()
        pending.extend((child, level + 1) for child in item.children)
    return result.model_dump()


class NativeInspector:
    """Owned by the desktop worker. Only interrupt() may run on another thread."""

    def __init__(self) -> None:
        self._job: _Job | None = None
        self._process: subprocess.Popen | None = None
        self._closing = Event()

    def _start(self) -> subprocess.Popen:
        if self._closing.is_set():
            raise OSError()
        if self._process is None:
            # A fixed executable with private pipes; never inherit a channel key
            # or pass any UI text. Attach to the job before sending the first HWND.
            self._job = _Job()
            self._process = subprocess.Popen(
                _COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, env={"SystemRoot": os.environ["SystemRoot"]},
            )
            self._job.assign(self._process)
        if self._process.poll() is not None or self._closing.is_set():
            raise OSError()
        return self._process

    def interrupt(self) -> None:
        self._closing.set()
        process = self._process
        if process is not None:
            _kill(process)

    def close(self) -> None:
        process = self._process
        if process is not None:
            try:
                process.stdin.close()  # Normal EOF lets the helper release COM.
                process.wait(0.1)
            except (OSError, subprocess.TimeoutExpired):
                _kill(process)
        if self._job is not None:
            self._job.close()
            self._job = None
        if process is not None:
            try:
                process.wait(0.1)
            except subprocess.TimeoutExpired:
                # Never overlap an unconfirmed process with another inspection.
                self._closing.set()
                LOGGER.warning("Native inspector exit is unconfirmed")
                return
            process.stdout.close()
            self._process = None

    def inspect(self, window: dict[str, Any], max_depth: int, max_nodes: int) -> dict[str, Any]:
        request = {"op": "inspect", "hwnd": window["hwnd"], "pid": window["pid"],
                   "max_depth": max_depth, "max_nodes": max_nodes}
        expired = Event()

        def watchdog() -> None:
            expired.set()
            _kill(process)

        try:
            process = self._start()
            timer = Timer(_DEADLINE, watchdog)
            timer.daemon = True
            timer.start()
            try:
                process.stdin.write(json.dumps(request).encode("ascii") + b"\n")
                process.stdin.flush()
                raw = process.stdout.readline(_MAX_LINE + 1)
            finally:
                timer.cancel()
                # A watchdog already past its wait could kill the next request
                # on this same process. Finish cancellation before reuse.
                timer.join()
            if expired.is_set() or self._closing.is_set() or len(raw) > _MAX_LINE or not raw.endswith(b"\n"):
                raise ValueError()
            reply = json.loads(raw.decode("utf-8"))
            if reply == {"error": "CONTROL_UNAVAILABLE"}:
                raise DesktopError("CONTROL_UNAVAILABLE", 422, "The window's root UI Automation control is unavailable.")
            if reply == {"error": "INVALID_REQUEST"}:
                raise DesktopError("INVALID_REQUEST", 422, "The native inspection request was rejected.")
            if reply == {"error": "UIA_UNAVAILABLE"}:
                raise OSError()
            return _validate(reply, window, max_depth, max_nodes)
        except DesktopError:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError):
            self.close()
            if expired.is_set():
                raise DesktopError("UIA_TIMEOUT", 504, "The native inspector timed out; provider work may continue.",
                                   uncertain=True) from None
            if self._closing.is_set():
                raise DesktopError("UIA_STOPPING", 503, "Native inspection was interrupted.", uncertain=True) from None
            raise DesktopError("UIA_UNAVAILABLE", 503, "The native UI Automation inspector is unavailable.") from None
