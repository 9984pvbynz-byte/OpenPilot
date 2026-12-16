"""Read Windows accessibility metadata on a single COM worker thread."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
from types import ModuleType
from typing import Any, Callable

from .desktop_activity import DesktopActivity
from .text_comparison import MAX_TEXT, compare_texts
from .uia_client import create_client


_COINIT_MULTITHREADED = 0
_PER_MONITOR_AWARE_V2 = -4
_DWMWA_CLOAKED = 14
_GA_ROOT = 2
_MAX_TITLE = 512
_MAX_CONTROL_TEXT = 256
_MAX_VALUE_TEXT = 1024
_MAX_LOCATOR_NODES = 2000
_MAX_ANCESTORS = 64
_PATTERNS = {
    "InvokePattern": (10000, "IUIAutomationInvokePattern"),
    "ValuePattern": (10002, "IUIAutomationValuePattern"),
    "TextPattern": (10014, "IUIAutomationTextPattern"),
    "SelectionPattern": (10001, "IUIAutomationSelectionPattern"),
    "TogglePattern": (10015, "IUIAutomationTogglePattern"),
    "ExpandCollapsePattern": (10005, "IUIAutomationExpandCollapsePattern"),
}
_UNSUPPORTED = frozenset((0x80040204, 0x80004002))
_DEFINITE_REJECTION = frozenset((0x80040200, 0x80070005, 0x80070057))
_TOGGLE_STATES = {0: "Off", 1: "On", 2: "Indeterminate"}
_EXPAND_STATES = {0: "Collapsed", 1: "Expanded", 2: "PartiallyExpanded", 3: "LeafNode"}


class DesktopError(Exception):
    def __init__(self, code: str, http_status: int, message: str, *, uncertain: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.uncertain = uncertain


def check_precondition(
    baseline: dict[str, Any], condition: dict[str, Any] | None, read: Callable[[], Any],
    *, read_identity: Callable[[], dict[str, str]] | None = None,
) -> str | bool:
    """Compare raw UIA data immediately before a guarded action. Never log either value."""
    if (not condition or condition["control"] != baseline.get("control")
            or condition["property"] != baseline.get("property") or condition["property"] not in ("value", "is_enabled")):
        raise DesktopError("PRECONDITION_UNAVAILABLE", 422, "The baseline does not match the action's observer.")
    try:
        actual = read()
    except Exception:
        raise DesktopError("PRECONDITION_UNAVAILABLE", 422, "The prior control state could not be checked.") from None
    expected_type = bool if condition["property"] == "is_enabled" else str
    if type(actual) is not expected_type or type(baseline.get("expected")) is not expected_type:
        raise DesktopError("PRECONDITION_UNAVAILABLE", 422, "The prior control state could not be checked.")
    if actual != baseline["expected"] or actual == condition["expected"]:
        raise DesktopError("PRECONDITION_CHANGED", 409, "The control state changed or the goal is already satisfied.")
    if "field_identity" in baseline:
        # Runtime IDs can be recycled while a write is awaiting approval. Compare
        # raw provider strings, never the truncated labels used for display.
        try:
            if read_identity is None:
                raise ValueError()
            identity = read_identity()
            if any(type(value) is not str for value in identity.values()):
                raise ValueError()
        except Exception:
            raise DesktopError("PRECONDITION_UNAVAILABLE", 422, "The field identity could not be checked.") from None
        if identity != baseline["field_identity"]:
            raise DesktopError("PRECONDITION_CHANGED", 409, "The field identity changed before the write.")
    return actual


def _display_text(value: str | None, maximum: int) -> str:
    # Sanitize malformed UTF-16 from a native provider before JSON encoding.
    return (value or "")[:maximum].encode("utf-8", errors="replace").decode("utf-8")


def _runtime_id(element: Any) -> list[int] | None:
    try:
        value = list(element.GetRuntimeId())
        if 1 <= len(value) <= 32 and all(type(item) is int and -(2**31) <= item < 2**31 for item in value):
            return value
    except Exception:
        pass
    return None


def _hresult(error: Exception) -> int | None:
    value = getattr(error, "hresult", None)
    return value & 0xFFFFFFFF if isinstance(value, int) else None


def _control_node(uia: Any, element: Any) -> dict[str, Any]:
    control = uia.Control(element=element)
    kind = control.ControlType
    return {
        "control_type": uia.ControlTypeNames.get(kind, f"UnknownControl({kind})"),
        "name": _display_text(control.Name, _MAX_CONTROL_TEXT),
        "automation_id": _display_text(control.AutomationId, _MAX_CONTROL_TEXT),
        "class_name": _display_text(control.ClassName, _MAX_CONTROL_TEXT),
        "bounds": _bounds(control.BoundingRectangle),
        "runtime_id": _runtime_id(element),
        "children": [],
    }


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
        self._open_input_desktop = _bind(user32, "OpenInputDesktop", (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD), wintypes.HANDLE)
        self._desktop_information = _bind(
            user32, "GetUserObjectInformationW",
            (wintypes.HANDLE, integer, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)), wintypes.BOOL,
        )
        self._close_desktop = _bind(user32, "CloseDesktop", (wintypes.HANDLE,), wintypes.BOOL)

    def require_default_desktop(self) -> None:
        # Never switch desktops, request UIAccess, or attempt elevation. Failure to
        # establish the current input desktop is an explicit refusal to operate.
        desktop = self._open_input_desktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if not desktop:
            raise DesktopError("DESKTOP_NOT_ALLOWED", 403, "The interactive input desktop cannot be verified.")
        try:
            name, needed = ctypes.create_unicode_buffer(256), wintypes.DWORD()
            if not self._desktop_information(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(needed)) or name.value.casefold() != "default":
                raise DesktopError("DESKTOP_NOT_ALLOWED", 403, "UIA control is allowed only on the Default interactive desktop.")
        finally:
            self._close_desktop(desktop)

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
            node = _control_node(self._uia, current)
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
        self._focus_guarded = False
        self._activity = DesktopActivity()
        self._walker: Any = None
        self._core: Any = None
        self.native_inspector = None
        if os.getenv("OPENPILOT_UIA_ENGINE") == "rust":
            from .native_uia import NativeInspector

            self.native_inspector = NativeInspector()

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
        try:
            if self.native_inspector is not None:
                self.native_inspector.close()
        finally:
            self._walker = self._automation = self._uia = self._core = None
            self._focus_guarded = False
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
            automation, self._focus_guarded = create_client(core, client)
            self._walker = automation.RawViewWalker
            self._automation, self._uia, self._core = automation, uia, core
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
        if self.native_inspector is not None:
            return self.native_inspector.inspect(window, max_depth, max_nodes)
        self._ensure_uia()
        try:
            element = self._automation.ElementFromHandle(window["hwnd"])
            valid_element = element and element.CurrentProcessId == window["pid"]
        except Exception:
            valid_element = False
        if not valid_element:
            raise DesktopError("CONTROL_UNAVAILABLE", 422, "The window's root UI Automation control is unavailable.")
        return {"window": window, **_TreeReader(self._uia, self._walker, max_depth, max_nodes).read(element)}

    def _resolve_control(self, target: dict[str, Any], control: dict[str, Any]) -> tuple[dict[str, Any], Any]:
        self._windows.require_default_desktop()
        window = self._find_window(target)
        self._ensure_uia()
        try:
            root = self._automation.ElementFromHandle(window["hwnd"])
            if not root or root.CurrentProcessId != window["pid"] or root.CurrentNativeWindowHandle != window["hwnd"]:
                raise DesktopError("CONTROL_UNAVAILABLE", 422, "The selected window's UIA root is unavailable.")
            stack, visits, unreadable = [(root, 0)], 0, False
            while stack:
                element, depth = stack.pop()
                visits += 1
                if visits > _MAX_LOCATOR_NODES or depth > _MAX_ANCESTORS:
                    raise DesktopError("CONTROL_SEARCH_LIMIT", 422, "The bounded control search was exhausted; inspect a smaller window.")
                runtime_id = _runtime_id(element)
                if runtime_id is None:
                    unreadable = True
                if runtime_id == control["runtime_id"]:
                    self._confirm_relationship(window, root, element)
                    return window, element
                try:
                    child = self._walker.GetFirstChildElement(element)
                    children = []
                    while child:
                        if visits + len(stack) + len(children) >= _MAX_LOCATOR_NODES:
                            raise DesktopError("CONTROL_SEARCH_LIMIT", 422, "The bounded control search was exhausted.")
                        children.append((child, depth + 1))
                        child = self._walker.GetNextSiblingElement(child)
                    stack.extend(reversed(children))
                except DesktopError:
                    raise
                except Exception:
                    unreadable = True
            if unreadable:
                raise DesktopError("CONTROL_UNAVAILABLE", 422, "The requested control could not be reliably located in the window.")
            raise DesktopError("CONTROL_NOT_FOUND", 404, "The discovered control is no longer present in the selected window.")
        except DesktopError:
            raise
        except Exception:
            raise DesktopError("CONTROL_UNAVAILABLE", 422, "The selected control or window is no longer readable.") from None

    def _confirm_relationship(self, window: dict[str, Any], root: Any, element: Any) -> None:
        current = self._windows.describe(window["hwnd"])
        if current is None or current["pid"] != window["pid"]:
            raise DesktopError("WINDOW_NOT_FOUND", 404, "The selected HWND and PID are no longer valid.")
        ancestor = element
        for _ in range(_MAX_ANCESTORS + 1):
            if not ancestor or ancestor.CurrentProcessId != window["pid"]:
                break
            if self._automation.CompareElements(ancestor, root):
                return
            ancestor = self._walker.GetParentElement(ancestor)
        raise DesktopError("CONTROL_TARGET_MISMATCH", 422, "The control does not belong to the selected window and process.")

    def _get_pattern(self, element: Any, name: str) -> Any:
        pattern_id, interface = _PATTERNS[name]
        try:
            raw = element.GetCurrentPattern(pattern_id)
            return raw.QueryInterface(getattr(self._core, interface)) if raw else None
        except Exception as exc:
            if _hresult(exc) in _UNSUPPORTED:
                return None
            raise DesktopError("PATTERN_QUERY_FAILED", 422, "The control's UIA Pattern could not be read.") from None

    def _required_pattern(self, element: Any, name: str) -> Any:
        pattern = self._get_pattern(element, name)
        if pattern is None:
            raise DesktopError("PATTERN_UNSUPPORTED", 422, f"The control does not support {name}.")
        return pattern

    def capabilities(self, target: dict[str, Any], control: dict[str, Any]) -> dict[str, Any]:
        window, element = self._resolve_control(target, control)
        try:
            node = _control_node(self._uia, element)
            enabled, password = bool(element.CurrentIsEnabled), bool(element.CurrentIsPassword)
        except Exception:
            raise DesktopError("CONTROL_UNAVAILABLE", 422, "The selected control's state is no longer readable.") from None
        patterns: dict[str, bool | None] = {}
        native_patterns: dict[str, Any] = {}
        errors = []
        for name in _PATTERNS:
            try:
                native_patterns[name] = self._get_pattern(element, name)
                patterns[name] = native_patterns[name] is not None
            except DesktopError as exc:
                patterns[name] = None
                errors.append({"pattern": name, "code": exc.code})
        value, read_only, truncated = None, None, False
        value_pattern = native_patterns.get("ValuePattern")
        if value_pattern is not None:
            try:
                read_only = bool(value_pattern.CurrentIsReadOnly)
            except Exception:
                errors.append({"pattern": "ValuePattern", "code": "VALUE_STATE_UNAVAILABLE"})
            if not password:
                try:
                    actual = value_pattern.CurrentValue
                    if not isinstance(actual, str):
                        raise TypeError("Invalid provider text")
                    value, truncated = _display_text(actual, _MAX_VALUE_TEXT), len(actual) > _MAX_VALUE_TEXT
                except Exception:
                    errors.append({"pattern": "ValuePattern", "code": "VALUE_READ_FAILED"})
        allowed = []
        if enabled and not password and self._focus_guarded:
            if patterns["InvokePattern"] is True:
                allowed.append("invoke")
            if patterns["ValuePattern"] is True and read_only is False:
                allowed.append("set-value")
        elif enabled and not password:
            for pattern in ("InvokePattern", "ValuePattern"):
                if patterns[pattern] is True:
                    errors.append({"pattern": pattern, "code": "UIA_FOCUS_UNAVAILABLE"})
        return {
            "window": window, "control": node, "exists": True, "patterns": patterns,
            "allowed_operations": allowed, "is_enabled": enabled, "is_read_only": read_only,
            "is_password": password, "current_value": value, "value_truncated": truncated, "pattern_errors": errors,
        }

    def _comparison_text(self, source: dict[str, Any]) -> str:
        window, element = self._resolve_control(source["target"], source["control"])
        if window["title"] != source["title"]:
            raise DesktopError("COMPARISON_TARGET_CHANGED", 409, "The selected window title changed.")
        try:
            if element.CurrentIsPassword:
                raise DesktopError("PASSWORD_CONTROL", 403, "Password control values cannot be read.")
            pattern = self._get_pattern(element, "TextPattern")
            if pattern is not None:
                # Allow two UTF-16 units per code point plus one whole overflow character.
                value = pattern.DocumentRange.GetText(2 * MAX_TEXT + 2)
            else:
                value = self._read_property(element, "value")
            if not isinstance(value, str) or "\0" in value:
                raise ValueError()
            if len(value) > MAX_TEXT:
                raise DesktopError("COMPARISON_TOO_LONG", 422, "The document exceeds the comparison limit.")
            units = len(value.encode("utf-16-le")) // 2
            # Win32 EDIT can silently cut Value at 4096 units, including mid-surrogate.
            if pattern is None and units >= 4095:
                raise ValueError()
            return value
        except DesktopError:
            raise
        except Exception:
            raise DesktopError("COMPARISON_UNAVAILABLE", 422, "Complete text could not be read.") from None

    def compare_values(self, left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
        return compare_texts(left["title"], self._comparison_text(left), right["title"], self._comparison_text(right))

    def read_text(self, source: dict[str, Any], start: int, digest: str | None) -> dict[str, Any]:
        from .text_reading import read_text

        return read_text(self._comparison_text(source), start, digest)

    def quote_text(
        self, sources: list[dict[str, Any]], source_index: int, quote_start: int, quote: str,
    ) -> dict[str, Any]:
        from .text_reading import quote_text

        texts = [self._comparison_text(item["source"]) for item in sources]
        return quote_text(texts, sources, source_index, quote_start, quote)

    def _action_access(self, element: Any) -> None:
        try:
            if element.CurrentIsPassword:
                raise DesktopError("PASSWORD_CONTROL", 403, "Password controls cannot be operated on.")
            if not element.CurrentIsEnabled:
                raise DesktopError("CONTROL_DISABLED", 422, "The selected control is disabled.")
        except DesktopError:
            raise
        except Exception:
            raise DesktopError("CONTROL_UNAVAILABLE", 422, "The control's current access state could not be verified.") from None

    @staticmethod
    def _action_result(
        operation: str, status: str, performed: bool | None, code: str, message: str,
        *, observed: dict[str, Any] | None = None, may_continue: bool = False,
    ) -> dict[str, Any]:
        return {
            "operation": operation, "verification_status": status, "action_performed": performed,
            "work_may_continue": may_continue, "observed": observed,
            "diagnostics": [{"code": code, "message": message}],
        }

    def _read_property(self, element: Any, property_name: str) -> str | bool:
        if element.CurrentIsPassword:
            raise DesktopError("PASSWORD_CONTROL", 403, "Password control values cannot be read.")
        if property_name == "name":
            return element.CurrentName
        if property_name == "is_enabled":
            enabled = element.CurrentIsEnabled
            if type(enabled) not in (int, bool):
                raise DesktopError("VERIFICATION_UNAVAILABLE", 422, "The enabled state could not be read.")
            return bool(enabled)
        if property_name == "value":
            return self._required_pattern(element, "ValuePattern").CurrentValue
        if property_name == "toggle_state":
            return _TOGGLE_STATES[self._required_pattern(element, "TogglePattern").CurrentToggleState]
        if property_name == "expand_collapse_state":
            return _EXPAND_STATES[self._required_pattern(element, "ExpandCollapsePattern").CurrentExpandCollapseState]
        raise DesktopError("INVALID_REQUEST", 422, "Unknown verification property.")

    def _verify(
        self, operation: str, target: dict[str, Any], control: dict[str, Any], property_name: str, expected: str | bool,
        *, before: str | bool | None = None,
    ) -> dict[str, Any]:
        try:
            _, element = self._resolve_control(target, control)
            actual = self._read_property(element, property_name)
            if type(actual) is not (bool if property_name == "is_enabled" else str):
                raise TypeError("Invalid provider property")
            observed = {"property": property_name, "value": _display_text(actual, _MAX_VALUE_TEXT) if isinstance(actual, str) else actual}
            # Compare the original value, never a truncated or sanitized display value.
            if type(actual) is type(expected) and actual == expected:
                if operation == "invoke" and type(before) is type(expected) and before == expected:
                    return self._action_result(
                        operation, "UNKNOWN", True, "VERIFICATION_ALREADY_SATISFIED",
                        "The expected state already existed before Invoke; no observable effect can be established. Inspect the current state before any further action.",
                        observed=observed,
                    )
                return self._action_result(operation, "VERIFIED", True, "STATE_MATCHED", "The freshly read control state matches the expectation.", observed=observed)
            return self._action_result(operation, "FAILED", True, "STATE_MISMATCH", "The freshly read control state differs from the expectation.", observed=observed)
        except Exception:
            return self._action_result(
                operation, "UNKNOWN", True, "VERIFICATION_UNAVAILABLE",
                "The action returned, but its result could not be read. Check the current state before any further action.",
            )

    def _native_failure(self, operation: str, error: Exception) -> dict[str, Any]:
        if _hresult(error) in _DEFINITE_REJECTION:
            return self._action_result(operation, "FAILED", False, "ACTION_REJECTED", "Windows explicitly rejected the action.")
        return self._action_result(
            operation, "UNKNOWN", None, "ACTION_OUTCOME_UNKNOWN",
            "The native action raised an error after it was called; it may have taken effect. Read the current state and do not automatically repeat it.",
            may_continue=True,
        )

    def _check_dispatch(self, input_stamp: int | None, *, uia: bool = True) -> None:
        # After slow provider reads, before entering a call that might have effects.
        self._windows.require_default_desktop()
        if uia and not self._focus_guarded:
            raise DesktopError("UIA_FOCUS_UNAVAILABLE", 409, "UIA automatic focus suppression is unconfirmed.")
        reason = self._activity.check(input_stamp)
        if reason:
            code = "DESKTOP_INPUT_CHANGED" if reason == "DESKTOP_IN_USE" else reason
            raise DesktopError(code, 409, "Desktop inactivity could not be confirmed before the native call.")

    def open_app(self, app_id: str, *, before_launch: Callable[[Callable[[], None]], None],
                 input_stamp: int | None = None) -> dict[str, Any]:
        from .desktop_apps import open_app

        # Launch uses Windows directly, without a UIA client or UIA focus changes.
        def check() -> None:
            before_launch(lambda: self._check_dispatch(input_stamp, uia=False))

        return open_app(app_id, before_launch=check)

    def verify_app(self, app_id: str) -> dict[str, Any]:
        from .desktop_apps import verify_app

        return verify_app(app_id)

    def invoke(
        self, target: dict[str, Any], control: dict[str, Any], verification: dict[str, Any] | None = None,
        *, precondition: dict[str, Any] | None = None, input_stamp: int | None = None,
    ) -> dict[str, Any]:
        _, element = self._resolve_control(target, control)
        self._action_access(element)
        pattern = self._required_pattern(element, "InvokePattern")
        before = None
        if precondition is not None and verification is None:
            raise DesktopError("PRECONDITION_UNAVAILABLE", 422, "A guarded Invoke requires an observer.")
        if verification is not None:
            try:
                _, observer = self._resolve_control(target, verification["control"])
                if precondition is None:
                    before = self._read_property(observer, verification["property"])
                    if type(before) is not (bool if verification["property"] == "is_enabled" else str):
                        raise TypeError("Invalid provider property")
            except DesktopError:
                raise
            except Exception:
                raise DesktopError("VERIFICATION_UNAVAILABLE", 422, "The proposed verification state is not readable before the action.") from None
            # Reading the observer may take time. Resolve and check the action target again.
            _, element = self._resolve_control(target, control)
            self._action_access(element)
            pattern = self._required_pattern(element, "InvokePattern")
        if precondition is not None and verification is not None:
            # Sample the observer after rechecking the target, immediately before Invoke.
            before = check_precondition(precondition, verification, lambda: self._read_property(observer, verification["property"]))
        self._check_dispatch(input_stamp)
        try:
            pattern.Invoke()
        except Exception as exc:
            return self._native_failure("invoke", exc)
        if verification is None:
            return self._action_result(
                "invoke", "UNKNOWN", True, "NO_VERIFICATION_CONDITION",
                "Invoke returned; no readable expected result was supplied. Inspect the current state before any further action.",
            )
        return self._verify("invoke", target, verification["control"], verification["property"], verification["expected"], before=before)

    def set_value(self, target: dict[str, Any], control: dict[str, Any], value: str,
                  *, precondition: dict[str, Any] | None = None, input_stamp: int | None = None) -> dict[str, Any]:
        _, element = self._resolve_control(target, control)
        self._action_access(element)
        pattern = self._required_pattern(element, "ValuePattern")
        try:
            read_only = bool(pattern.CurrentIsReadOnly)
        except Exception:
            raise DesktopError("VALUE_STATE_UNAVAILABLE", 422, "The control's read-only state could not be verified.") from None
        if read_only:
            raise DesktopError("CONTROL_READ_ONLY", 422, "The selected ValuePattern is read-only.")
        if precondition is not None:
            def read_identity() -> dict[str, str]:
                widget = self._uia.Control(element=element)
                identity = {"name": widget.Name, "automation_id": widget.AutomationId}
                if "window_title" in precondition["field_identity"]:
                    kind = widget.ControlType
                    window = self._windows.describe(target["hwnd"])
                    if window is None or window["pid"] != target["pid"]:
                        raise ValueError()
                    identity.update(window_title=window["title"],
                                    control_type=self._uia.ControlTypeNames.get(kind, f"UnknownControl({kind})"))
                return identity

            condition = {"control": control, "property": "value", "expected": value}
            check_precondition(precondition, condition, lambda: pattern.CurrentValue, read_identity=read_identity)
        self._check_dispatch(input_stamp)
        try:
            pattern.SetValue(value)
        except Exception as exc:
            return self._native_failure("set-value", exc)
        return self._verify("set-value", target, control, "value", value)
