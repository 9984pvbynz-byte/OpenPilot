"""No real launcher, signatures, foreground windows or input in these tests."""

from contextlib import nullcontext
import ctypes
from ctypes import wintypes
from pathlib import PureWindowsPath as WinPath
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openpilot_runtime import desktop_apps as apps
from openpilot_runtime.windows_uia import DesktopError


@pytest.mark.parametrize(("goal", "app_id"), [
    ("帮我打开钉钉", "dingtalk"), ("请帮我启动 DingTalk！", "dingtalk"), ("打开计算器", "calculator"),
    ("启动记事本", "notepad"), (" Please launch notepad. ", "notepad"), ("OPEN Calculator", "calculator"),
    ("start 钉钉", "dingtalk"), ("不要打开钉钉", None), ("别帮我打开钉钉", None),
    ("打开钉钉然后启动计算器", None), ("打开计算器并关闭", None), ("打开钉钉\n", None),
    ("open notepad.exe", None), (r"open C:\notepad", None), ("open notepad --file", None),
    ("open Calculator; open notepad", None), ("打开钉钉。打开钉钉", None), ("launch notepad &", None),
    ("打开网页", None), ("don't open notepad", None), ("open dıngtalk", None),
])
def test_only_one_explicit_open_goal(goal, app_id):
    assert apps.resolve_open_goal(goal) == app_id


@pytest.mark.parametrize("path", [
    r"\\host\share\DingTalkLauncher.exe", r"C:\DingTalkLauncher.exe --arg",
    r"C:\Else\..\DingTalkLauncher.exe", r".\DingTalkLauncher.exe", r"C:\DingTalk.exe",
    r"C:\evil.exe:DingTalkLauncher.exe", r"C:\DingTalkLauncher.lnk", r'"C:\DingTalkLauncher.exe"',
])
def test_bad_machine_registration_is_not_a_command(path):
    assert apps._local_launcher(path) is None


def test_title_or_filename_alone_cannot_verify_an_app(monkeypatch):
    launcher = WinPath(r"C:\Windows\System32\notepad.exe")
    windows = Mock()
    windows.find.return_value = [
        {"hwnd": 1, "pid": 100, "title": "Notepad"},
        {"hwnd": 2, "pid": 200, "title": "Notepad"},
        {"hwnd": 3, "pid": 300, "title": "unrelated title"},
    ]
    windows.describe.side_effect = [{"pid": 201}, {"pid": 300}]
    monkeypatch.setattr(apps, "_target", lambda app: (windows, launcher))
    monkeypatch.setattr(apps, "_identity", {
        100: (WinPath(r"C:\Temp\notepad.exe"), ""),
        200: (launcher, ""),
        300: (WinPath(r"C:\Apps\Notepad.exe"), "Microsoft.WindowsNotepad_8wekyb3d8bbwe"),
    }.__getitem__)
    assert apps.verify_app("notepad") == {"app_id": "notepad", "pid": 300, "hwnd": 3}
    assert not apps._matches("calculator", launcher, WinPath("CalculatorApp.exe"), "Fake")
    assert apps._matches("calculator", launcher, WinPath("CalculatorApp.exe"), "Microsoft.WindowsCalculator_8wekyb3d8bbwe")


@pytest.fixture
def calculator_frame(monkeypatch):
    launcher = WinPath(r"C:\Windows\System32\calc.exe")
    identities = {
        100: (launcher.parent / "ApplicationFrameHost.exe", ""),
        200: (WinPath(r"C:\Apps\CalculatorApp.exe"), "Microsoft.WindowsCalculator_8wekyb3d8bbwe"),
    }
    windows = Mock()
    windows.find.return_value = [{"hwnd": 10, "pid": 100, "title": "Calculator"}]
    windows.describe.return_value = {"pid": 100}
    monkeypatch.setattr(apps, "_target", lambda app: (windows, launcher))
    monkeypatch.setattr(apps, "_identity", identities.__getitem__)
    monkeypatch.setattr(apps, "_trusted_file", Mock(side_effect=AssertionError("Duplicate launch")))

    def frame_class(hwnd, buffer, size):
        assert hwnd == 10
        buffer.value = "ApplicationFrameWindow"
        return len(buffer.value)

    def owner(hwnd, pid):
        assert hwnd == 20
        ctypes.cast(pid, ctypes.POINTER(wintypes.DWORD)).contents.value = 200
        return 1

    user = Mock()
    user.GetClassNameW.side_effect = frame_class
    user.FindWindowExW.return_value = 20
    user.IsWindowVisible.return_value = True
    user.GetWindowThreadProcessId.side_effect = owner
    monkeypatch.setattr(apps.c, "WinDLL", lambda name: user, raising=False)
    return SimpleNamespace(windows=windows, identities=identities, user=user)


def test_hosted_calculator_reuses_and_rechecks_the_app_owned_window(calculator_frame):
    expected = {"app_id": "calculator", "hwnd": 20, "pid": 200}
    assert apps.open_app("calculator", before_launch=lambda: pytest.fail("Duplicate launch")) == expected
    assert apps.verify_app("calculator") == expected
    calculator_frame.user.FindWindowExW.assert_called_with(10, None, "Windows.UI.Core.CoreWindow", None)
    calculator_frame.user.IsWindowVisible.return_value = False
    with pytest.raises(DesktopError) as error:
        apps.verify_app("calculator")
    assert error.value.code == "APP_NOT_VISIBLE"


@pytest.mark.parametrize(("pid", "image", "package"), [
    (100, r"C:\Temp\ApplicationFrameHost.exe", ""),
    (200, "CalculatorApp.exe", "UnrelatedPackage"),
    (200, "Other.exe", "Microsoft.WindowsCalculator_8wekyb3d8bbwe"),
])
def test_hosted_calculator_requires_both_process_identities(calculator_frame, pid, image, package):
    calculator_frame.identities[pid] = (WinPath(image), package)
    with pytest.raises(DesktopError) as error:
        apps.verify_app("calculator")
    assert error.value.code == "APP_NOT_VISIBLE"


@pytest.mark.parametrize(("method", "responses"), [
    ("GetClassNameW", [0]),
    ("FindWindowExW", [None]),
    ("FindWindowExW", [20, None]),
    ("GetWindowThreadProcessId", [OSError()]),
])
def test_hosted_calculator_requires_readable_stable_content(calculator_frame, method, responses):
    getattr(calculator_frame.user, method).side_effect = responses
    with pytest.raises(DesktopError) as error:
        apps.verify_app("calculator")
    assert error.value.code == "APP_NOT_VISIBLE"


def test_hosted_calculator_rechecks_frame_owner(calculator_frame):
    calculator_frame.windows.describe.return_value = {"pid": 101}
    with pytest.raises(DesktopError) as error:
        apps.verify_app("calculator")
    assert error.value.code == "APP_NOT_VISIBLE"


def test_dingtalk_needs_matching_location_and_publisher(monkeypatch):
    launcher = apps._local_launcher(r"D:\Apps\Ding Ding\DingTalkLauncher.exe")
    assert launcher
    trusted = Mock(side_effect=OSError)
    monkeypatch.setattr(apps, "_trusted_file", trusted)
    assert not apps._matches("dingtalk", launcher, WinPath(r"C:\Temp\DingTalk.exe"), "")
    trusted.assert_not_called()
    with pytest.raises(OSError):
        apps._matches("dingtalk", launcher, launcher.parent / "main/current_new/DingTalk.exe", "")
    trusted.side_effect = None
    trusted.return_value = nullcontext()
    assert apps._matches("dingtalk", launcher, launcher.parent / "main/current/DingTalk.exe", "")


def test_invalid_id_never_reaches_desktop(monkeypatch):
    monkeypatch.setattr(apps, "_Win32Windows", lambda: pytest.fail("Unexpected desktop access"))
    with pytest.raises(DesktopError, match="Unknown application"):
        apps.open_app("calc.exe", before_launch=lambda: pytest.fail("Unexpected launch"))


APP = {"app_id": "notepad", "hwnd": 42, "pid": 12}


@pytest.fixture
def desktop(monkeypatch):
    calls = []
    launcher = WinPath(r"C:\Windows\System32\notepad.exe")
    native = SimpleNamespace(
        CreateProcess=Mock(side_effect=lambda *args: calls.append("launch") or (1, 2, 3, 4)),
        CloseHandle=Mock(),
    )
    monkeypatch.setitem(sys.modules, "_winapi", native)
    monkeypatch.setattr(apps, "subprocess", SimpleNamespace(STARTUPINFO=object))
    monkeypatch.setattr(apps, "os", SimpleNamespace(environ={"SystemRoot": "Windows", "EXAMPLE_KEY": "unused"}))
    monkeypatch.setattr(apps, "_target", lambda app: (Mock(), launcher))
    monkeypatch.setattr(apps, "_visible", Mock(return_value=None))
    monkeypatch.setattr(apps, "_trusted_file", Mock(return_value=nullcontext()))
    waits = []
    monkeypatch.setattr(apps, "time", SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append))
    return SimpleNamespace(native=native, calls=calls, before=lambda: calls.append("guard"), waits=waits)


def test_visible_app_is_reused_and_verify_never_reopens(desktop):
    apps._visible.side_effect = [APP, None]
    assert apps.open_app("notepad", before_launch=desktop.before) == APP
    with pytest.raises(DesktopError) as error:
        apps.verify_app("notepad")
    assert error.value.code == "APP_NOT_VISIBLE"
    assert desktop.calls == []
    apps._trusted_file.assert_not_called()


def test_one_launch_follows_guard_and_requires_window_evidence(desktop):
    apps._visible.side_effect = [None, None, APP]
    assert apps.open_app("notepad", before_launch=desktop.before) == APP
    assert desktop.calls == ["guard", "launch"]
    args = desktop.native.CreateProcess.call_args.args
    assert args[0] == r"C:\Windows\System32\notepad.exe" and args[1] == f'"{args[0]}"'
    assert args[4] is False and args[6] == {"SystemRoot": "Windows"}
    assert sorted(call.args[0] for call in desktop.native.CloseHandle.call_args_list) == [1, 2]


def test_activity_or_untrusted_file_prevents_launch(desktop):
    def pause():
        raise DesktopError("DESKTOP_IN_USE", 409, "Paused")

    with pytest.raises(DesktopError) as paused:
        apps.open_app("notepad", before_launch=pause)
    assert paused.value.code == "DESKTOP_IN_USE" and not paused.value.uncertain
    apps._trusted_file.side_effect = OSError()
    with pytest.raises(DesktopError) as unavailable:
        apps.open_app("notepad", before_launch=desktop.before)
    assert unavailable.value.code == "APP_NOT_AVAILABLE" and not unavailable.value.uncertain
    assert desktop.calls == []


def test_windows_rejection_is_definite(desktop):
    desktop.native.CreateProcess.side_effect = OSError()
    with pytest.raises(DesktopError) as error:
        apps.open_app("notepad", before_launch=desktop.before)
    assert error.value.code == "APP_OPEN_FAILED" and not error.value.uncertain


@pytest.mark.parametrize("failure", ["timeout", "observation", "handle"])
def test_after_submission_unknown_never_retries(desktop, failure):
    if failure == "observation":
        apps._visible.side_effect = [None, DesktopError("DESKTOP_NOT_ALLOWED", 403, "Session changed")]
    if failure == "handle":
        desktop.native.CloseHandle.side_effect = OSError()
    with pytest.raises(DesktopError) as error:
        apps.open_app("notepad", before_launch=desktop.before)
    assert error.value.code == "APP_OPEN_UNKNOWN" and error.value.uncertain
    assert desktop.calls == ["guard", "launch"]
    if failure == "timeout":
        assert 2 < sum(desktop.waits) <= 3
