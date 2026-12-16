"""Explicit, one-shot manual window operations. No unattended input retries."""

import ctypes as c
from ctypes import wintypes as w
from time import monotonic, sleep

from ..desktop_activity import DesktopActivity
from ..windows_uia import DesktopError, _bind, _Win32Windows
from .catalog import EXTENSIONS

FOREGROUND = frozenset(key for key, item in EXTENSIONS.items()
                      if item["permission"] in ("desktop.window.write", "desktop.input"))


class _ThreadInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND), ("focus", w.HWND),
                ("capture", w.HWND), ("menu", w.HWND), ("move", w.HWND), ("caret", w.HWND), ("rect", w.RECT)]


class _Mouse(c.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class _Key(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", c.c_size_t)]


class _Payload(c.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class _Input(c.Structure):
    _fields_ = [("kind", w.DWORD), ("payload", _Payload)]


def _refuse(code="WINDOW_CHANGED", *, uncertain=False):
    raise DesktopError(code, 409, "Cannot establish the approved target and effect.", uncertain=uncertain)


def focused_edit(user, hwnd):
    """Only standard Win32 text edits in this window, excluding read-only and password styles."""
    thread = user.GetWindowThreadProcessId(w.HWND(hwnd), None)
    info = _ThreadInfo(c.sizeof(_ThreadInfo))
    if not thread or not user.GetGUIThreadInfo(thread, c.byref(info)) or not info.focus or info.flags & ~1 or info.capture:
        return 0
    child = w.HWND(info.focus)
    name = c.create_unicode_buffer(128)
    if (not user.IsChild(w.HWND(hwnd), child) or not user.GetClassNameW(child, name, len(name))
            or name.value.casefold() != "edit" or not user.IsWindowEnabled(child)
            or not user.IsWindowVisible(child) or user.GetWindowLongW(child, -16) & (0x20 | 0x800)):
        return 0
    return info.focus


def _key_events(args):
    def key(code, up=False, unicode=False):
        event = _Key(0, code, 4) if unicode else _Key(code)
        if up:
            event.flags |= 2
        return _Input(1, _Payload(key=event))

    if "keys" in args:
        if args["keys"] == "ctrl+a":
            return [key(17), key(65), key(65, True), key(17, True)]
        code = {"left": 37, "right": 39, "up": 38, "down": 40, "home": 36, "end": 35}[args["keys"]]
        return [key(code), key(code, True)]
    if not args["text"] or any(ord(ch) < 32 or ord(ch) == 127 for ch in args["text"]):
        _refuse("INPUT_TEXT_INVALID")
    units = memoryview(args["text"].encode("utf-16-le")).cast("H")
    return [key(unit, up, True) for unit in units for up in (False, True)]


def _mouse_events(tool, args, user):
    hit = _bind(user, "WindowFromPoint", (w.POINT,), w.HWND)
    root = _bind(user, "GetAncestor", (w.HWND, w.UINT), w.HWND)
    left, top, width, height = [user.GetSystemMetrics(i) for i in (76, 77, 78, 79)]

    def event(flags, data=0):
        return _Input(0, _Payload(mouse=_Mouse(0, 0, data, flags)))

    def move(x, y):
        if (not left <= x < left + width or not top <= y < top + height
                or root(hit(w.POINT(x, y)), 2) != args["hwnd"]):
            _refuse("INPUT_TARGET_MISMATCH")
        # Use the centre of this physical pixel in the virtual desktop's absolute coordinate space.
        dx = ((x - left) * 65536 + 32768) // width
        dy = ((y - top) * 65536 + 32768) // height
        return _Input(0, _Payload(mouse=_Mouse(dx, dy, 0, 0xC001)))

    first = move(args["x"], args["y"])
    if tool == "desktop.mouse.move":
        return [first]
    if tool == "desktop.mouse.drag":
        return [first, event(2), move(args["to_x"], args["to_y"]), event(4)]
    if tool == "desktop.mouse.scroll":
        if args["delta"] == 0:
            _refuse("INPUT_DELTA_INVALID")
        return [first, event(0x0800, args["delta"])]
    pair = [event(8), event(16)] if args["button"] == "right" else [event(2), event(4)]
    return [first, *pair, *(pair if args["button"] == "double" else [])]


def _submit(user, events):
    send = _bind(user, "SendInput", (w.UINT, c.POINTER(_Input), c.c_int), w.UINT)
    batch = (_Input * len(events))(*events)
    count = send(len(events), batch, c.sizeof(_Input))
    if count != len(events):
        # A partial batch can leave a button or modifier held. Release only the submitted downs.
        pending = {}
        for item in events[:count]:
            if item.kind:
                key = item.payload.key
                identity = key.vk, key.scan
                if key.flags & 2:
                    pending.pop(identity, None)
                else:
                    pending[identity] = _Input(1, _Payload(key=_Key(key.vk, key.scan, key.flags | 2)))
            else:
                flag = item.payload.mouse.flags
                if flag in (2, 8):
                    pending[flag] = _Input(0, _Payload(mouse=_Mouse(0, 0, 0, flag * 2)))
                elif flag in (4, 16):
                    pending.pop(flag // 2, None)
        for release in reversed(pending.values()):
            send(1, c.byref(release), c.sizeof(_Input))
        _refuse("INPUT_NOT_CONFIRMED", uncertain=True)
    return {"events": count}


def operate(tool, args, guard, stamp, readback):
    windows = _Win32Windows()
    windows.set_thread_dpi(-4)
    user = c.WinDLL("user32")
    foreground = _bind(user, "GetForegroundWindow", (), w.HWND)
    target = args["hwnd"]
    handle = w.HWND(target)

    def identity():
        windows.require_default_desktop()
        name, pid = c.create_unicode_buffer(513), w.DWORD()
        if (not user.IsWindowVisible(handle) or not user.GetWindowThreadProcessId(handle, c.byref(pid))
                or pid.value != args["pid"] or not user.GetWindowTextW(handle, name, len(name))
                or name.value != args["title"] or not windows.describe(target) and not user.IsIconic(handle)):
            _refuse()

    def admit():
        guard()
        identity()
        if reason := DesktopActivity().check(stamp):
            _refuse(reason)

    def observe():
        identity()
        if tool == "desktop.window.activate":
            return {"foreground": True} if foreground() == target else None
        if tool == "desktop.window.set-state":
            state = "minimized" if user.IsIconic(handle) else "maximized" if user.IsZoomed(handle) else "normal"
            return {"state": state} if state == args["state"] else None
        if tool == "desktop.window.set-bounds":
            window = windows.describe(target)
            if window:
                bounds = window["bounds"]
                if [bounds[k] for k in ("left", "top", "width", "height")] == [args[k] for k in ("x", "y", "width", "height")]:
                    return {"window": window}
        return None

    if readback:
        result = observe()
        if not result:
            _refuse("WINDOW_EFFECT_UNCONFIRMED", uncertain=True)
        return result
    admit()
    if tool == "desktop.window.set-state":
        user.ShowWindowAsync(handle, {"minimized": 6, "maximized": 3, "normal": 9}[args["state"]])
    elif tool == "desktop.window.set-bounds":
        left, top, width, height = [user.GetSystemMetrics(i) for i in (76, 77, 78, 79)]
        if not (left <= args["x"] <= left + width - args["width"] and top <= args["y"] <= top + height - args["height"]):
            _refuse("WINDOW_BOUNDS_INVALID")
        user.SetWindowPos(handle, None, args["x"], args["y"], args["width"], args["height"], 0x4014)
    else:
        if user.IsIconic(handle):
            _refuse("WINDOW_MINIMIZED")
        if foreground() != target:
            user.SetForegroundWindow(handle)
    if tool.startswith("desktop.window."):
        deadline = monotonic() + 1
        while monotonic() < deadline:
            if result := observe():
                return result
            sleep(0.04)
        _refuse("WINDOW_EFFECT_UNCONFIRMED", uncertain=True)
    if foreground() != target:
        _refuse("INPUT_TARGET_MISMATCH", uncertain=True)
    admit()
    keyboard = "edit_hwnd" in args
    events = _key_events(args) if keyboard else _mouse_events(tool, args, user)
    if keyboard and focused_edit(user, target) != args["edit_hwnd"]:
        _refuse("INPUT_TARGET_MISMATCH")
    if foreground() != target or any(user.GetAsyncKeyState(key) & 0x8000 for key in (1, 2, 4, 16, 17, 18, 91, 92)):
        _refuse("INPUT_TARGET_MISMATCH")
    return _submit(user, events)
