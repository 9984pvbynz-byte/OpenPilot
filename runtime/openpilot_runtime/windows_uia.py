"""Read Windows accessibility metadata on a single COM worker thread."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from types import ModuleType
from typing import Any


_COINIT_MULTITHREADED = 0
_PER_MONITOR_AWARE_V2 = -4
_DWMWA_CLOAKED = 14
_GA_ROOT = 2
_MAX_TITLE = 512
_MAX_CONTROL_TEXT = 256


class DesktopError(Exception):
    def __init__(self, code: str, http_status: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def _display_text(value: str | None, maximum: int) -> str:
    # Sanitize malformed UTF-16 from a native provider before JSON encoding.
    return (value or "")[:maximum].encode("utf-8", errors="replace").decode("utf-8")


def _bounds(rect: Any) -> dict[str, int]:
    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
    return {
        "left": left, "top": top, "right": right, "bottom": bottom,
        "width": max(0, right - left), "height": max(0, bottom - top),
    }


def _bind(dll: Any, name: str, args: tuple[Any, ...], result: Any) -> Any:
    function = getattr(dll, name)
    function.argtypes = args
    function.restype = result
    return function


class _Win32Windows:
    def __init__(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        dwmapi = ctypes.WinDLL("dwmapi")
        hwnd, integer = wintypes.HWND, ctypes.c_int
        self._callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, hwnd, wintypes.LPARAM)
        self._enumerate = _bind(user32, "EnumWindows", (self._callback_type, wintypes.LPARAM), wintypes.BOOL)
        self._visible = _bind(user32, "IsWindowVisible", (hwnd,), wintypes.BOOL)
        self._minimized = _bind(user32, "IsIconic", (hwnd,), wintypes.BOOL)
        self._ancestor = _bind(user32, "GetAncestor", (hwnd, wintypes.UINT), hwnd)
        self._title = _bind(user32, "GetWindowTextW", (hwnd, wintypes.LPWSTR, integer), integer)
        self._pid = _bind(user32, "GetWindowThreadProcessId", (hwnd, ctypes.POINTER(wintypes.DWORD)), wintypes.DWORD)
        self._rect = _bind(user32, "GetWindowRect", (hwnd, ctypes.POINTER(wintypes.RECT)), wintypes.BOOL)
        self._dwm_attribute = _bind(dwmapi, "DwmGetWindowAttribute", (hwnd, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD), ctypes.c_long)
        self.set_thread_dpi = _bind(user32, "SetThreadDpiAwarenessContext", (ctypes.c_void_p,), ctypes.c_void_p)

    def describe(self, hwnd: int) -> dict[str, Any] | None:
        if self._ancestor(hwnd, _GA_ROOT) != hwnd or not self._visible(hwnd) or self._minimized(hwnd):
            return None
        cloaked = wintypes.DWORD()
        if self._dwm_attribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return None

        buffer = ctypes.create_unicode_buffer(_MAX_TITLE + 1)
        if not self._title(hwnd, buffer, len(buffer)):
            return None
        title = _display_text(buffer.value, _MAX_TITLE)
        pid, rect = wintypes.DWORD(), wintypes.RECT()
        if not title.strip() or not self._pid(hwnd, ctypes.byref(pid)) or not self._rect(hwnd, ctypes.byref(rect)):
            return None
        bounds = _bounds(rect)
        if not bounds["width"] or not bounds["height"]:
            return None
        return {"title": title, "hwnd": hwnd, "pid": pid.value, "bounds": bounds}

    def find(self, title: str | None, *, exact: bool, limit: int) -> list[dict[str, Any]]:
        needle = title.strip().casefold() if title else ""
        matches: list[dict[str, Any]] = []
        callback_failed = False

        @self._callback_type
        def visit(hwnd: int, _param: int) -> bool:
            nonlocal callback_failed
            try:
                window = self.describe(hwnd)
                if window is not None:
                    candidate = window["title"].strip().casefold()
                    if (candidate == needle if exact else needle in candidate):
                        matches.append(window)
                return len(matches) < limit
            except Exception:
                # ctypes callbacks cannot propagate exceptions across the native boundary.
                callback_failed = True
                return False

        if (not self._enumerate(visit, 0) and len(matches) < limit) or callback_failed:
            raise DesktopError("WINDOW_ENUMERATION_FAILED", 503, "Windows could not enumerate visible windows.")
        return matches


class _TreeReader:
    def __init__(self, uia: Any, walker: Any, max_depth: int, max_nodes: int) -> None:
        self._uia = uia
        self._walker = walker
        self._max_depth = max_depth
        self._max_nodes = max_nodes
        self._attempts = self._node_count = self._inaccessible = 0
        self._truncated = False

    def _visit(self, current: Any, depth: int) -> dict[str, Any] | None:
        self._attempts += 1
        try:
            control = self._uia.Control(element=current)
            kind = control.ControlType
            node = {
                "control_type": self._uia.ControlTypeNames.get(kind, f"UnknownControl({kind})"),
                "name": _display_text(control.Name, _MAX_CONTROL_TEXT),
                "automation_id": _display_text(control.AutomationId, _MAX_CONTROL_TEXT),
                "class_name": _display_text(control.ClassName, _MAX_CONTROL_TEXT),
                "bounds": _bounds(control.BoundingRectangle),
                "children": [],
            }
        except Exception:
            self._inaccessible += 1
            return None

        self._node_count += 1
        # One child/sibling probe at the boundary distinguishes an exact fit
        # from truncation without reading any further metadata.
        try:
            child = self._walker.GetFirstChildElement(current)
        except Exception:
            self._inaccessible += 1
            return node
        while child:
            if depth >= self._max_depth or self._attempts >= self._max_nodes:
                self._truncated = True
                break
            child_node = self._visit(child, depth + 1)
            if child_node is not None:
                node["children"].append(child_node)
            try:
                child = self._walker.GetNextSiblingElement(child)
            except Exception:
                self._inaccessible += 1
                break
        return node

    def read(self, element: Any) -> dict[str, Any]:
        root = self._visit(element, 0)
        if root is None:
            raise DesktopError("CONTROL_UNAVAILABLE", 422, "The window's root UI Automation control could not be read.")
        return {
            "root": root, "node_count": self._node_count, "truncated": self._truncated,
            "warnings": (
                [{"code": "CONTROL_UNAVAILABLE", "count": self._inaccessible}]
                if self._inaccessible else []
            ),
        }


def _import_uia() -> ModuleType:
    # comtypes implicitly initializes its importing thread. Make that one
    # initialization MTA too, and balance it separately from our explicit one.
    first_import = "comtypes" not in sys.modules
    missing = object()
    previous_flags = getattr(sys, "coinit_flags", missing)
    if first_import:
        sys.coinit_flags = _COINIT_MULTITHREADED
    try:
        import comtypes
    finally:
        if first_import:
            if previous_flags is missing:
                del sys.coinit_flags
            else:
                sys.coinit_flags = previous_flags
    if first_import:
        comtypes.CoUninitialize()

    import uiautomation
    return uiautomation


class WindowsUIA:
    """Keep apartment, per-thread DPI context and native pointers on the owner thread."""

    def __init__(self) -> None:
        self._dpi_context: int | None = None
        self._uia: ModuleType | None = None
        self._automation: Any = None
        self._walker: Any = None

    def __enter__(self) -> WindowsUIA:
        if sys.platform != "win32":
            raise DesktopError("UIA_UNAVAILABLE", 503, "Windows UI Automation is available only on Windows.")
        self._windows = _Win32Windows()
        self._dpi_context = self._windows.set_thread_dpi(_PER_MONITOR_AWARE_V2)
        if not self._dpi_context:
            raise DesktopError("UIA_UNAVAILABLE", 503, "The desktop's physical pixel coordinate space is unavailable.")

        ole32 = ctypes.WinDLL("ole32")
        initialize = _bind(ole32, "CoInitializeEx", (ctypes.c_void_p, wintypes.DWORD), ctypes.c_long)
        self._uninitialize = _bind(ole32, "CoUninitialize", (), None)
        if initialize(None, _COINIT_MULTITHREADED) < 0:
            self._windows.set_thread_dpi(self._dpi_context)
            raise DesktopError("UIA_UNAVAILABLE", 503, "The UI Automation COM apartment could not be initialized.")
        return self

    def __exit__(self, *_: Any) -> None:
        self._walker = self._automation = self._uia = None
        self._uninitialize()
        self._windows.set_thread_dpi(self._dpi_context)

    def _ensure_uia(self) -> None:
        if self._uia is not None:
            return
        try:
            uia = _import_uia()
            from comtypes import client

            # The package's public shortcut methods use a global COM client.
            # Own native walker pointers here so they can be released before COM.
            core = client.GetModule("UIAutomationCore.dll")
            automation = client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=core.IUIAutomation)
            self._walker = automation.RawViewWalker
            self._automation, self._uia = automation, uia
        except Exception:
            raise DesktopError("UIA_UNAVAILABLE", 503, "The Windows UI Automation client could not be initialized.") from None

    def list_windows(self, title: str | None, max_windows: int) -> dict[str, Any]:
        matches = self._windows.find(title, exact=False, limit=max_windows + 1)
        return {"windows": matches[:max_windows], "truncated": len(matches) > max_windows}

    def _find_window(self, target: dict[str, Any]) -> dict[str, Any]:
        if "title" in target:
            matches = self._windows.find(target["title"], exact=True, limit=2)
            if len(matches) > 1:
                raise DesktopError("AMBIGUOUS_WINDOW", 409, "More than one window has that title; select HWND and PID from the list.")
            window = matches[0] if matches else None
        else:
            window = self._windows.describe(target["hwnd"])
            if window is not None and window["pid"] != target["pid"]:
                window = None
        if window is None:
            raise DesktopError("WINDOW_NOT_FOUND", 404, "The requested visible window was not found.")
        return window

    def inspect(self, target: dict[str, Any], max_depth: int, max_nodes: int) -> dict[str, Any]:
        window = self._find_window(target)
        self._ensure_uia()
        try:
            element = self._automation.ElementFromHandle(window["hwnd"])
            valid_element = element and element.CurrentProcessId == window["pid"]
        except Exception:
            valid_element = False
        if not valid_element:
            raise DesktopError("CONTROL_UNAVAILABLE", 422, "The window's root UI Automation control is unavailable.")
        return {"window": window, **_TreeReader(self._uia, self._walker, max_depth, max_nodes).read(element)}
