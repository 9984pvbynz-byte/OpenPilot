"""Read-only projections of the existing desktop worker and Win32 snapshots."""

from collections import Counter
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime
import locale
import os
import platform
from time import monotonic, sleep
from typing import get_args

from .. import desktop_apps
from ..windows_uia import DesktopError, _bind, _Win32Windows
from .window_actions import focused_edit


def _contains(box, x, y):
    return box["left"] <= x < box["right"] and box["top"] <= y < box["bottom"]


def _overlaps(a, b):
    return (max(a["left"], b["left"]) < min(a["right"], b["right"]) and
            max(a["top"], b["top"]) < min(a["bottom"], b["bottom"]))


def controls(tool, args, worker, request_id):
    target = {k: args[k] for k in ("hwnd", "pid")}
    result = worker.submit(request_id, "inspect", {"target": target, "max_depth": 12, "max_nodes": 500}).result()
    if isinstance(result, DesktopError):
        raise result
    if any(target[k] != result["window"][k] for k in target):
        raise DesktopError("WINDOW_CHANGED", 409, "The selected window changed.")
    paths = []

    def collect(node, parents):
        current = {**node, "children": []}
        paths.append((current, parents))
        for child in node["children"]:
            collect(child, [*parents, current])

    collect(result["root"], [])
    truncated = result["truncated"] or bool(result["warnings"])
    if tool == "desktop.control.summary":
        return {"counts": dict(Counter(node["control_type"] for node, _ in paths)), "truncated": truncated}
    if tool == "desktop.control.ancestors":
        matches = [parents for node, parents in paths if node["automation_id"] == args["automation_id"]]
        if truncated or len(matches) != 1:
            raise DesktopError("CONTROL_NOT_UNIQUE", 409, "Cannot identify a unique control.")
        items = matches[0]
    elif tool == "desktop.control.at-point":
        items = [node for node, _ in paths if _contains(node["bounds"], args["x"], args["y"])]
    else:
        items = [node for node, _ in paths if args["query"].casefold() in node["name"].casefold()]
    return {"items": items, "truncated": truncated}


def _version(path):
    library = c.WinDLL("version")
    get_size = _bind(library, "GetFileVersionInfoSizeW", (w.LPCWSTR, c.c_void_p), w.DWORD)
    read = _bind(library, "GetFileVersionInfoW", (w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p), w.BOOL)
    lookup = _bind(library, "VerQueryValueW", (c.c_void_p, w.LPCWSTR, c.c_void_p, c.c_void_p), w.BOOL)
    size = get_size(str(path), None)
    if not 0 < size <= 2**21:
        raise OSError()
    data = c.create_string_buffer(size)
    pointer, length = c.POINTER(w.DWORD)(), w.UINT()
    if not read(str(path), 0, size, data) or not lookup(data, "\\", c.byref(pointer), c.byref(length)) or length.value < 16:
        raise OSError()
    return ".".join(map(str, [pointer[2] >> 16, pointer[2] & 65535, pointer[3] >> 16, pointer[3] & 65535]))


def _displays(user):
    result = []
    callback = c.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, c.POINTER(w.RECT), w.LPARAM)

    @callback
    def collect(monitor, dc, bounds, data):
        box = bounds.contents
        result.append(f"{box.left},{box.top} · {box.right - box.left} × {box.bottom - box.top}")
        return True

    if not user.EnumDisplayMonitors(None, None, collect, 0):
        raise OSError()
    return {"displays": result}


def system(tool):
    if tool == "system.info":
        return {"system": platform.system(), "version": platform.version(), "architecture": platform.machine(),
                "cpus": os.cpu_count() or 0}
    if tool == "system.time":
        now = datetime.now().astimezone()
        return {"time": now.isoformat(), "timezone": str(now.tzinfo)}
    if tool == "system.locale":
        return {"language": locale.getlocale()[0] or "C", "encoding": locale.getencoding()}
    raise ValueError()


def desktop(tool, args):
    windows = _Win32Windows()
    windows.require_default_desktop()
    windows.set_thread_dpi(-4)
    user = c.WinDLL("user32")
    foreground = _bind(user, "GetForegroundWindow", (), w.HWND)
    if tool == "system.displays":
        return _displays(user)
    if tool == "desktop.mouse.position":
        point = w.POINT()
        if not user.GetCursorPos(c.byref(point)):
            raise OSError()
        return {"x": point.x, "y": point.y}
    if tool == "desktop.keyboard.locks":
        return {key: bool(user.GetKeyState(code) & 1) for key, code in (("caps", 20), ("num", 144), ("scroll", 145))}
    if tool == "desktop.apps.list":
        return {"apps": list(get_args(desktop_apps.AppId))}
    hwnd, pid = args.get("hwnd"), args.get("pid")
    if tool.startswith("wait."):
        deadline = monotonic() + 4
        get_pid = _bind(user, "GetWindowThreadProcessId", (w.HWND, c.POINTER(w.DWORD)), w.DWORD)
        while monotonic() < deadline:
            windows.require_default_desktop()
            if tool == "wait.window":
                matches = windows.find(args["query"], exact=False, limit=2)
                if len(matches) == 1:
                    return {"window": matches[0]}
            elif tool == "wait.window-closed":
                owner = w.DWORD()
                if not get_pid(hwnd, c.byref(owner)) or owner.value != pid:
                    return {"closed": True}
            elif foreground() == hwnd:
                current = windows.describe(hwnd)
                if current and current["pid"] == pid:
                    return {"window": current}
            sleep(0.15)
        raise DesktopError("CONDITION_TIMEOUT", 408, "The window condition was not observed.")
    if tool == "desktop.window.foreground":
        hwnd = foreground()
        if not hwnd:
            raise OSError()
    if hwnd:
        current = windows.describe(hwnd)
        if not current or pid and current["pid"] != pid:
            raise DesktopError("WINDOW_CHANGED", 409, "The selected window is no longer visible.")
        if tool == "desktop.window.foreground":
            return {"window": current}
        if tool == "desktop.window.state":
            return {"window": current, "foreground": foreground() == hwnd, "maximized": bool(user.IsZoomed(w.HWND(hwnd))),
                    "edit_hwnd": focused_edit(user, hwnd)}
        if tool in ("desktop.app.identify", "desktop.app.version"):
            path, _ = desktop_apps._identity(pid)
            if windows.describe(hwnd) != current:
                raise DesktopError("WINDOW_CHANGED", 409, "The selected window changed.")
            if tool == "desktop.app.version":
                return {"program": path.name, "version": _version(path)}
            return {"program": path.name, "pid": pid}
    visible = windows.find(None, exact=False, limit=201)
    if len(visible) > 200:
        raise DesktopError("WINDOW_LIMIT", 409, "The visible window list is incomplete.")
    if tool == "desktop.window.at-point":
        for item in visible:
            if _contains(item["bounds"], args["x"], args["y"]):
                return {"window": item}
        raise DesktopError("WINDOW_NOT_FOUND", 404, "No visible window at the point.")
    if tool == "desktop.window.overlap":
        above = visible[:visible.index(current)]
        return {"windows": [item for item in above if _overlaps(current["bounds"], item["bounds"])]}
    if tool == "desktop.window.by-process":
        return {"windows": [item for item in visible if item["pid"] == pid]}
    if tool == "desktop.apps.running":
        return {"apps": sorted({str(item["pid"]) for item in visible})}
    if tool == "desktop.app.windows":
        app = args["app_id"]
        _, launcher = desktop_apps._target(app)
        matches = []
        for item in visible:
            try:
                if desktop_apps._app_window(app, launcher, item["hwnd"], item["pid"]):
                    matches.append(item)
            except OSError:
                continue
        return {"windows": matches}
    raise ValueError()
