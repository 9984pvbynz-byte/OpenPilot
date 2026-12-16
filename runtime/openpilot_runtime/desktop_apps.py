"""Open one known Windows app; never take a command, path or arguments from a goal."""

from collections.abc import Callable
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import sys
import time
from typing import Literal, get_args
from uuid import UUID

from .windows_uia import DesktopError, _bind, _Win32Windows


AppId = Literal["dingtalk", "notepad", "calculator"]
_ALIASES = {"钉钉": "dingtalk", "记事本": "notepad", "计算器": "calculator"}
_OPEN = re.compile(
    r"(?:(?:请|麻烦)? *(?:帮我|帮忙|给我)? *(?:打开|启动) *|(?:please +)?(?:open|launch|start) +)"
    r"(钉钉|记事本|计算器|dingtalk|notepad|calculator) *[。.!！]?", re.IGNORECASE | re.ASCII,
)
_SYSTEM = {"notepad": "notepad.exe", "calculator": "calc.exe"}
_PACKAGED = {
    "notepad": ("notepad.exe", "Microsoft.WindowsNotepad_8wekyb3d8bbwe"),
    "calculator": ("calculatorapp.exe", "Microsoft.WindowsCalculator_8wekyb3d8bbwe"),
}


def resolve_open_goal(goal: str) -> str | None:
    if len(goal) > 80:
        return None
    match = _OPEN.fullmatch(goal.strip(" "))
    if not match:
        return None
    alias = match[1].lower()
    return _ALIASES.get(alias, alias)


class _TrustFile(c.Structure):
    _fields_ = [("size", w.DWORD), ("path", w.LPCWSTR), ("handle", w.HANDLE), ("subject", c.c_void_p)]


class _TrustData(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("policy", c.c_void_p), ("sip", c.c_void_p),
        ("ui", w.DWORD), ("revocation", w.DWORD), ("choice", w.DWORD),
        ("file", c.POINTER(_TrustFile)), ("action", w.DWORD), ("state", w.HANDLE),
        ("url", w.LPCWSTR), ("flags", w.DWORD), ("context", w.DWORD), ("settings", c.c_void_p),
    ]


class _ProviderCert(c.Structure):
    # Only the first two fields of CRYPT_PROVIDER_CERT are read.
    _fields_ = [("size", w.DWORD), ("cert", c.c_void_p)]


def _signed_by_dingtalk(path: str, handle: int) -> bool:
    """Check the actual Authenticode signer, offline, with no prompts or shell."""
    trust, ptr = c.WinDLL("wintrust"), c.c_void_p
    verify = _bind(trust, "WinVerifyTrust", (w.HWND, ptr, ptr), w.LONG)
    provider = _bind(trust, "WTHelperProvDataFromStateData", (w.HANDLE,), ptr)
    signer = _bind(trust, "WTHelperGetProvSignerFromChain", (ptr, w.DWORD, w.BOOL, w.DWORD), ptr)
    cert = _bind(trust, "WTHelperGetProvCertFromChain", (ptr, w.DWORD), c.POINTER(_ProviderCert))
    name = _bind(c.WinDLL("crypt32"), "CertGetNameStringW",
                 (ptr, w.DWORD, w.DWORD, c.c_char_p, w.LPWSTR, w.DWORD), w.DWORD)
    policy = c.create_string_buffer(UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
    file = _TrustFile(c.sizeof(_TrustFile), path, handle, None)
    data = _TrustData(size=c.sizeof(_TrustData), ui=2, choice=1, file=c.pointer(file), action=1, flags=0x1000)
    try:
        if verify(-1, policy, c.byref(data)) != 0 or not data.state:
            return False
        chain = provider(data.state)
        first = chain and signer(chain, 0, False, 0)
        leaf = first and cert(first, 0)
        if not leaf or not leaf.contents.cert:
            return False
        value = c.create_unicode_buffer(256)
        for oid, expected in ((b"2.5.4.3", "DingTalk Technology Co., Ltd."), (b"2.5.4.5", "91330110MA2B00R29G")):
            if name(leaf.contents.cert, 3, 0, oid, value, len(value)) != len(expected) + 1 or value.value != expected:
                return False
        return True
    finally:
        data.action = 2  # WTD_STATEACTION_CLOSE
        verify(-1, policy, c.byref(data))


def _local_launcher(raw: str) -> PureWindowsPath | None:
    # Reject UNC/device paths, arguments, quoted commands, alternate streams and traversal.
    if not re.fullmatch(r'[a-zA-Z]:\\[^:"/<>|?*\x00-\x1f]+', raw):
        return None
    path = PureWindowsPath(raw)
    if path.name.lower() == "dingtalklauncher.exe" and ".." not in path.parts:
        return path
    return None


def _dingtalk_launcher() -> PureWindowsPath | None:
    import winreg

    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\DingTalk.exe"
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as entry:
                raw, kind = winreg.QueryValueEx(entry, "")
            path = _local_launcher(raw) if kind == winreg.REG_SZ else None
            if path and _bind(c.WinDLL("kernel32"), "GetDriveTypeW", (w.LPCWSTR,), w.UINT)(path.anchor) == 3:
                return path
        except OSError:
            continue
    return None


@contextmanager
def _trusted_file(path: PureWindowsPath, *, dingtalk: bool):
    """Keep the entry point open without write/delete sharing through CreateProcess."""
    import _winapi

    if Path(path).resolve(strict=True) != path:
        raise OSError()
    handle = _winapi.CreateFile(str(path), 0x80000000, 1, 0, 3, 0, 0)
    try:
        if dingtalk and not _signed_by_dingtalk(str(path), handle):
            raise OSError()
        yield
    finally:
        _winapi.CloseHandle(handle)


def _matches(app_id: str, launcher: PureWindowsPath, image: PureWindowsPath, package: str) -> bool:
    if app_id != "dingtalk":
        return image == launcher or (image.name.lower(), package) == _PACKAGED[app_id]
    if image not in (launcher.parent / "main" / version / "DingTalk.exe" for version in ("current", "current_new")):
        return False
    with _trusted_file(image, dingtalk=True):
        return True


def _identity(pid: int) -> tuple[PureWindowsPath, str]:
    kernel = c.WinDLL("kernel32")
    size_ptr = c.POINTER(w.DWORD)
    process = _bind(kernel, "OpenProcess", (w.DWORD, w.BOOL, w.DWORD), w.HANDLE)
    query = _bind(kernel, "QueryFullProcessImageNameW", (w.HANDLE, w.DWORD, w.LPWSTR, size_ptr), w.BOOL)
    family = _bind(kernel, "GetPackageFamilyName", (w.HANDLE, size_ptr, w.LPWSTR), w.LONG)
    close = _bind(kernel, "CloseHandle", (w.HANDLE,), w.BOOL)
    handle = process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise OSError()
    try:
        image, package = c.create_unicode_buffer(32768), c.create_unicode_buffer(256)
        if not query(handle, 0, image, c.byref(w.DWORD(len(image)))):
            raise OSError()
        ok = family(handle, c.byref(w.DWORD(len(package))), package) == 0
        return PureWindowsPath(image.value), package.value if ok else ""
    finally:
        close(handle)


def _target(app_id: str) -> tuple[_Win32Windows, PureWindowsPath]:
    if app_id not in get_args(AppId):
        raise DesktopError("APP_UNSUPPORTED", 422, "Unknown application.")
    if sys.platform == "win32":
        windows = _Win32Windows()
        windows.require_default_desktop()
        if app_id == "dingtalk":
            launcher = _dingtalk_launcher()
            if launcher:
                return windows, launcher
        else:
            directory = c.create_unicode_buffer(32768)
            system = _bind(c.WinDLL("kernel32"), "GetSystemDirectoryW", (w.LPWSTR, w.UINT), w.UINT)
            if 0 < system(directory, len(directory)) < len(directory):
                return windows, PureWindowsPath(directory.value) / _SYSTEM[app_id]
    raise DesktopError("APP_NOT_AVAILABLE", 404, "No trusted installation was found.")


def _frame_content(frame: int) -> tuple[int, int] | None:
    """Read the visible CoreWindow directly parented by a Windows application frame."""
    user = c.WinDLL("user32")
    get_class = _bind(user, "GetClassNameW", (w.HWND, w.LPWSTR, c.c_int), c.c_int)
    name = c.create_unicode_buffer(256)
    if not get_class(frame, name, len(name)) or name.value != "ApplicationFrameWindow":
        return None
    find = _bind(user, "FindWindowExW", (w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR), w.HWND)
    visible = _bind(user, "IsWindowVisible", (w.HWND,), w.BOOL)
    owner = _bind(user, "GetWindowThreadProcessId", (w.HWND, c.POINTER(w.DWORD)), w.DWORD)
    child = find(frame, None, "Windows.UI.Core.CoreWindow", None)
    pid = w.DWORD()
    if not child or not visible(child) or not owner(child, c.byref(pid)) or not pid.value:
        return None
    return child, pid.value


def _app_window(app_id: str, launcher: PureWindowsPath, hwnd: int, pid: int) -> tuple[int, int] | None:
    image, package = _identity(pid)
    if _matches(app_id, launcher, image, package):
        return hwnd, pid
    if app_id != "calculator" or image != launcher.parent / "ApplicationFrameHost.exe":
        return None

    # A system frame can outlive the application it hosts. Check the child on both
    # sides of the package lookup and keep its own HWND and PID together.
    content = _frame_content(hwnd)
    if content is None:
        return None
    child_image, child_package = _identity(content[1])
    if (child_image.name.lower(), child_package) != _PACKAGED[app_id]:
        return None
    return content if _frame_content(hwnd) == content else None


def _visible(app_id: str, windows: _Win32Windows, launcher: PureWindowsPath) -> dict | None:
    for window in windows.find(None, exact=False, limit=sys.maxsize):
        hwnd, pid = window["hwnd"], window["pid"]
        try:
            target = _app_window(app_id, launcher, hwnd, pid)
        except OSError:
            continue
        if target is None:
            continue
        current = windows.describe(hwnd)
        if current and current["pid"] == pid:
            return {"app_id": app_id, "hwnd": target[0], "pid": target[1]}
    return None


def verify_app(app_id: str) -> dict:
    result = _visible(app_id, *_target(app_id))
    if not result:
        raise DesktopError("APP_NOT_VISIBLE", 404, "No visible window with a verified application identity.")
    return result


def _launch(launcher: PureWindowsPath, before_launch: Callable[[], None]) -> None:
    import _winapi

    # No inherited handles, model keys, PATH resolution, shell or user-supplied arguments.
    allowed = {"systemroot", "windir", "systemdrive", "userprofile", "appdata", "localappdata",
               "programdata", "programfiles", "programfiles(x86)", "temp", "tmp", "username", "userdomain"}
    env = {key: value for key, value in os.environ.items() if key.lower() in allowed}
    startup = subprocess.STARTUPINFO()
    path = str(launcher)
    before_launch()
    try:
        process, thread, _, _ = _winapi.CreateProcess(
            path, f'"{path}"', None, None, False, 0, env, str(launcher.parent), startup,
        )
    except OSError:
        raise DesktopError("APP_OPEN_FAILED", 503, "Windows rejected the application launch.") from None
    # The application belongs to the user, not to the Runtime supervisor.
    try:
        try:
            _winapi.CloseHandle(thread)
        finally:
            _winapi.CloseHandle(process)
    except OSError:
        raise DesktopError("APP_OPEN_UNKNOWN", 409, "Windows returned a handle error after launch.", uncertain=True) from None


def open_app(app_id: str, *, before_launch: Callable[[], None]) -> dict:
    windows, launcher = _target(app_id)
    result = _visible(app_id, windows, launcher)
    if result:
        return result
    submitted = False
    try:
        with _trusted_file(launcher, dingtalk=app_id == "dingtalk"):
            _launch(launcher, before_launch)
            submitted = True
        deadline = time.monotonic() + 2.8
        while time.monotonic() < deadline:
            windows.require_default_desktop()
            result = _visible(app_id, windows, launcher)
            if result and time.monotonic() <= deadline:
                return result
            time.sleep(max(0.0, min(0.12, deadline - time.monotonic())))
    except Exception as exc:
        if not submitted:
            if isinstance(exc, OSError):
                raise DesktopError("APP_NOT_AVAILABLE", 404, "No trusted installation was found.") from None
            raise
    raise DesktopError("APP_OPEN_UNKNOWN", 409, "Launch submitted; no verified window confirmed.", uncertain=True)
