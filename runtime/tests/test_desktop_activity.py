"""All timings are synthetic: never wait for or observe a physical input device."""

import ctypes

import pytest

from openpilot_runtime import desktop_activity as activity
from openpilot_runtime.desktop_activity import DesktopActivity, InputSample, QUIET_MS


@pytest.mark.parametrize(("stamp", "now", "ok", "idle"), [
    (50, 1000, True, 950), (0xffff_fff0, 10, True, 26), (100, 95, True, None), (0, 1200, False, None),
])
def test_windows_input_counter(monkeypatch, stamp, now, ok, idle):
    def sample(ptr):
        info = ctypes.cast(ptr, ctypes.POINTER(activity._LastInput)).contents
        assert info.cbSize == ctypes.sizeof(activity._LastInput)
        info.dwTime = stamp
        return ok
    monkeypatch.setattr(activity, "_input_api", lambda: (sample, lambda: now))
    assert activity.read_input() == (InputSample(stamp, idle) if idle is not None else None)


def test_single_click_can_settle_but_newer_input_never_slips_through():
    waits = []
    samples = iter([InputSample(0, 5), InputSample(0, QUIET_MS), InputSample(1, QUIET_MS * 3)])
    guard = DesktopActivity(lambda: next(samples), waits.append)
    marker = guard.begin()
    assert marker == 0 and len(waits) == 1 and 0 < waits[0] < 0.8
    assert guard.check(marker) is None
    assert guard.check(marker) == "DESKTOP_IN_USE" and len(waits) == 1


def test_unavailable_api_cannot_grant_idle(monkeypatch):
    def unavailable():
        raise OSError()
    monkeypatch.setattr(activity, "_input_api", unavailable)
    guard = DesktopActivity(wait=lambda _: pytest.fail("No input signal"))
    assert guard.check(guard.begin()) == "DESKTOP_INPUT_UNAVAILABLE"
