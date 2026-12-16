"""Session input timing only. Never inspect keys, pointer positions or window contents."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from functools import cache
import time


QUIET_MS = 750
PAUSE_REASONS = {
    "DESKTOP_IN_USE": "Recent desktop input detected. The operation has not been submitted.",
    "DESKTOP_INPUT_UNAVAILABLE": "Could not verify desktop inactivity. The operation has not been submitted.",
}


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


@cache
def _input_api():
    last_input = ctypes.WinDLL("user32").GetLastInputInfo
    last_input.argtypes, last_input.restype = [ctypes.POINTER(_LastInput)], wintypes.BOOL
    ticks = ctypes.WinDLL("kernel32").GetTickCount
    ticks.argtypes, ticks.restype = [], wintypes.DWORD
    return last_input, ticks


@dataclass(frozen=True)
class InputSample:
    stamp: int
    idle_ms: int


def read_input() -> InputSample | None:
    try:
        last_input, ticks = _input_api()
        info = _LastInput(ctypes.sizeof(_LastInput), 0)
        if not last_input(ctypes.byref(info)):
            return None
        # Both counters wrap at 32 bits. A future/ambiguous tick is not proof of idle.
        elapsed = (ticks() - info.dwTime) & 0xffff_ffff
        return InputSample(info.dwTime, elapsed) if elapsed < 0x8000_0000 else None
    except (AttributeError, OSError):
        return None


class DesktopActivity:
    def __init__(self, sample=read_input, wait=time.sleep):
        self.sample = sample
        self.wait = wait

    def begin(self) -> int | None:
        first = self.sample()
        if first is None:
            return None
        if first.idle_ms < QUIET_MS:
            # Allow a single approval/resume click to settle, never poll for idle.
            self.wait((QUIET_MS - first.idle_ms + 20) / 1000)
        return first.stamp

    def check(self, stamp: int | None) -> str | None:
        current = self.sample()
        if current is None or stamp is None:
            return "DESKTOP_INPUT_UNAVAILABLE"
        if current.stamp != stamp or current.idle_ms < QUIET_MS:
            return "DESKTOP_IN_USE"
        return None


class TurnInput:
    """Capture the submit/approve/resume click, never its key or coordinates."""

    def __init__(self, activity: DesktopActivity):
        self._activity = activity
        sample = activity.sample()
        self._stamp = sample.stamp if sample else None

    def changed(self, stamp: int | None) -> str | None:
        if stamp is None or self._stamp is None:
            return "DESKTOP_INPUT_UNAVAILABLE"
        return "DESKTOP_IN_USE" if stamp != self._stamp else None

    def poll(self) -> str | None:
        sample = self._activity.sample()
        return self.changed(sample.stamp if sample else None)
