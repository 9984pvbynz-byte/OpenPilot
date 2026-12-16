"""Compare WindowsUIA and its release Rust inspector, using only an owned hidden HWND.

Run after cargo build --release: runtime/.venv/Scripts/python.exe -B scripts/benchmark-uia.py
No enumeration, user windows, input, screenshots, Runtime storage or model calls.
One cold call, then 30 warm calls through DesktopWorker; memory is a snapshot, not a peak.
The default includes the title bar. --no-menu-right intentionally reproduces the
restricted test desktop where Python-first may see 41 nodes but Rust sees 43.
"""

import argparse
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import json
from math import ceil
from multiprocessing import Pipe, Process
import os
import platform
from pathlib import Path
from statistics import median
import subprocess
import sys
from threading import Thread
from time import perf_counter
from uuid import uuid4
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.windows_uia import DesktopError, WindowsUIA, _bind, _bounds

SAMPLES = 30
LABEL = "测试区域 🌟"
# READOBJECTS | CREATEWINDOW | WRITEOBJECTS. No SWITCHDESKTOP.
BASE_RIGHTS = 0x0083
CREATE_MENU = 0x0004


def fixture(pipe, plain, warm_menu, rights):
    """Only this thread targets a fresh, non-input desktop. Never switch desktops."""
    user = c.WinDLL("user32", use_last_error=True)
    kernel = c.WinDLL("kernel32")
    create = _bind(user, "CreateWindowExW", (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                   c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p), w.HWND)
    destroy = _bind(user, "DestroyWindow", (w.HWND,), w.BOOL)
    visible = _bind(user, "IsWindowVisible", (w.HWND,), w.BOOL)
    get_rect = _bind(user, "GetWindowRect", (w.HWND, c.POINTER(w.RECT)), w.BOOL)
    post = _bind(user, "PostThreadMessageW", (w.DWORD, w.UINT, w.WPARAM, w.LPARAM), w.BOOL)
    get = _bind(user, "GetMessageW", (c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT), w.BOOL)
    dispatch = _bind(user, "DispatchMessageW", (c.POINTER(w.MSG),), c.c_ssize_t)
    owner = kernel.GetCurrentThreadId()

    def on_eof():
        try:
            pipe.recv()
        except EOFError:
            pass
        post(owner, 0x0012, 0, 0)

    # UIA skips children when the root lacks WS_VISIBLE. Give the fixture its
    # own invisible desktop, so the tree is populated without displaying a UI.
    new_desktop = _bind(user, "CreateDesktopW",
                        (w.LPCWSTR, w.LPCWSTR, c.c_void_p, w.DWORD, w.DWORD, c.c_void_p), w.HANDLE)
    use = _bind(user, "SetThreadDesktop", (w.HANDLE,), w.BOOL)
    current = _bind(user, "GetThreadDesktop", (w.DWORD,), w.HANDLE)
    close = _bind(user, "CloseDesktop", (w.HANDLE,), w.BOOL)
    previous = current(owner)
    desktop_name = "OpenPilot" + uuid4().hex
    desktop = new_desktop(desktop_name, None, None, 0, rights, None)
    if not previous or not desktop or not use(desktop) or current(owner) != desktop:
        raise c.WinError(c.get_last_error())
    title = "OpenPilot UIA · 本地夹具"
    root = create(0x08000000, "#32770", title, 0x90000000 if plain else 0x10CF0000,
                  0, 0, 620, 600, None, None, None, None)
    if not root:
        raise c.WinError(c.get_last_error())
    try:
        menu_items = None
        if warm_menu:
            get_menu = _bind(user, "GetSystemMenu", (w.HWND, w.BOOL), w.HMENU)
            count = _bind(user, "GetMenuItemCount", (w.HMENU,), c.c_int)
            menu_items = count(get_menu(root, False))
        for i in range(12):
            for col, kind in enumerate(("STATIC", "EDIT", "BUTTON")):
                text = (LABEL + str(i), "text", "操作")[col]
                hwnd = create(0, kind, text, 0x50000000, 10 + col * 185, 10 + i * 40,
                              175, 25, root, 100 + 3 * i + col, None, None)
                if not hwnd or not visible(hwnd):
                    raise RuntimeError("Fixture control unavailable")
        rect = w.RECT()
        assert current(owner) == desktop and get_rect(root, c.byref(rect))
        Thread(target=on_eof, daemon=True).start()
        window = {"hwnd": root, "pid": os.getpid(), "title": title, "bounds": _bounds(rect)}
        pipe.send((desktop_name, window, menu_items))
        msg = w.MSG()
        while (code := get(c.byref(msg), None, 0, 0)) > 0:
            dispatch(c.byref(msg))
        assert code == 0 and current(owner) == desktop
    finally:
        destroy(root)
        assert use(previous) and close(desktop)


def private_bytes(process=None):
    """PROCESS_MEMORY_COUNTERS_EX.PrivateUsage, not the peak or the working set."""
    kernel = c.WinDLL("kernel32", use_last_error=True)
    counters = _bind(kernel, "K32GetProcessMemoryInfo", (w.HANDLE, c.c_void_p, w.DWORD), w.BOOL)
    handle = int(process._handle) if process else _bind(kernel, "GetCurrentProcess", (), w.HANDLE)()

    class Counters(c.Structure):
        _fields_ = [("cb", w.DWORD), ("faults", w.DWORD), ("sizes", c.c_size_t * 9)]

    values = Counters()
    values.cb = c.sizeof(values)
    if not counters(handle, c.byref(values), values.cb):
        raise c.WinError(c.get_last_error())
    return values.sizes[-1]


def private_launch(desktop):
    """CPython Popen doesn't expose STARTUPINFO.lpDesktop. In the test process
    only, retain its pipes and process handles but target our invisible desktop.
    """
    import _winapi
    from openpilot_runtime.native_uia import _COMMAND

    class Startup(c.Structure):
        _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR),
                    ("title", w.LPWSTR), ("geometry", w.DWORD * 7), ("flags", w.DWORD),
                    ("show", w.WORD), ("length", w.WORD), ("data", c.c_void_p),
                    ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]

    class ProcessInfo(c.Structure):
        _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]

    create = _bind(c.WinDLL("kernel32", use_last_error=True), "CreateProcessW",
                   (w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p, w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR,
                    c.POINTER(Startup), c.POINTER(ProcessInfo)), w.BOOL)

    def launch(exe, command, attrs, thread_attrs, inherit, flags, env, cwd, info):
        assert command == subprocess.list2cmdline(_COMMAND)
        startup, child = Startup(), ProcessInfo()
        startup.cb, startup.desktop, startup.flags = c.sizeof(startup), desktop, info.dwFlags
        startup.stdin, startup.stdout, startup.stderr = int(info.hStdInput), int(info.hStdOutput), int(info.hStdError)
        environment = c.create_unicode_buffer("SystemRoot=" + env["SystemRoot"] + "\0")
        if not create(str(_COMMAND[0]), c.create_unicode_buffer(command), None, None, True, flags | 0x400,
                      environment, None, c.byref(startup), c.byref(child)):
            raise c.WinError(c.get_last_error())
        return child.process, child.thread, child.pid, child.tid

    return patch.object(_winapi, "CreateProcess", launch)


def measure(pipe, engine, name, window, rights):
    # Both Runtime variants already have the agent tool contracts loaded.
    import openpilot_runtime.agent.tools  # noqa: F401

    os.environ["OPENPILOT_UIA_ENGINE"] = engine
    target = {"hwnd": window["hwnd"], "pid": window["pid"]}

    class OwnedWindows(WindowsUIA):
        def __enter__(self):
            user = c.WinDLL("user32", use_last_error=True)
            open_desktop = _bind(user, "OpenDesktopW", (w.LPCWSTR, w.DWORD, w.BOOL, w.DWORD), w.HANDLE)
            self.use = _bind(user, "SetThreadDesktop", (w.HANDLE,), w.BOOL)
            self.close_desktop = _bind(user, "CloseDesktop", (w.HANDLE,), w.BOOL)
            current = _bind(user, "GetThreadDesktop", (w.DWORD,), w.HANDLE)
            self.previous = current(c.WinDLL("kernel32").GetCurrentThreadId())
            self.desktop = open_desktop(name, 0, False, rights)
            if not self.previous or not self.desktop or not self.use(self.desktop):
                raise c.WinError(c.get_last_error())
            return super().__enter__()

        def __exit__(self, *args):
            super().__exit__(*args)
            assert self.use(self.previous) and self.close_desktop(self.desktop)

        def _find_window(self, requested):
            # Only bypass the visibility filter for this exact fixture. Both
            # real UIA clients must still check the root's CurrentProcessId.
            assert requested == target
            return window.copy()

    backend = OwnedWindows()
    worker = DesktopWorker(lambda: backend)
    samples = []
    trees = {}

    def read(identifier, depth=12, nodes=500):
        args = {"target": target, "max_depth": depth, "max_nodes": nodes}
        return worker.submit(identifier, "inspect", args).result(20)

    launch = private_launch(name)
    launch.start()
    try:
        for i in range(SAMPLES + 1):
            start = perf_counter()
            result = read(str(i))
            samples.append(1000 * (perf_counter() - start))
            if isinstance(result, DesktopError):
                raise RuntimeError(result.code)
            assert result == trees.setdefault("full", result), "Inconsistent repeated snapshot"
        trees["root"] = read("depth", depth=0)
        trees["limited"] = read("nodes", nodes=4)
        trees["exact"] = read("exact", nodes=result["node_count"])
        window["pid"] = 0xFFFFFFFF
        mismatch = read("mismatch")
        assert isinstance(mismatch, DesktopError) and mismatch.code == "CONTROL_UNAVAILABLE"
        helper = backend.native_inspector._process if backend.native_inspector else None
        assert (helper is not None) == (engine == "rust")
        warm = sorted(samples[1:])
        metrics = {
            "first_ms": round(samples[0], 3),
            "median_ms": round(median(warm), 3),
            "p95_ms": round(warm[ceil(SAMPLES * 0.95) - 1], 3),
            "python_private_bytes": private_bytes(),
            "helper_private_bytes": private_bytes(helper) if helper else 0,
        }
    finally:
        launch.stop()
        worker.close()
    assert not worker._thread.is_alive()
    if helper:
        assert helper.wait(1) == 0
    pipe.send((trees, metrics))


@contextmanager
def isolated(function, *args):
    parent, child = Pipe()
    process = Process(target=function, args=(child, *args))
    process.start()
    child.close()
    try:
        if not parent.poll(60):
            raise TimeoutError(function.__name__)
        yield process.pid, parent.recv()
    finally:
        parent.close()
        process.join(3)
        if process.is_alive():
            process.terminate()
            process.join(2)
        assert process.exitcode == 0, (function.__name__, process.exitcode)


def differences(left, right, path=""):
    if left == right:
        return
    if isinstance(left, dict) and isinstance(right, dict) and left.keys() == right.keys():
        for key in left:
            yield from differences(left[key], right[key], f"{path}/{key}")
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            def describe(items):
                return [n["control_type"] if isinstance(n, dict) else n for n in items]
            yield path, describe(left), describe(right)
        else:
            for i, child in enumerate(left):
                yield from differences(child, right[i], f"{path}/{i}")
    else:
        yield path, str(left)[:100], str(right)[:100]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust-first", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plain", action="store_true", help="No title bar or system menu")
    mode.add_argument("--warm-menu", action="store_true", help="Explicitly request the system menu before inspection")
    parser.add_argument("--no-menu-right", action="store_true",
                        help="Reproduce missing DESKTOP_CREATEMENU on the test desktop (may fail comparison)")
    args = parser.parse_args()
    metrics, trees = {}, {}
    order = ("rust", "python") if args.rust_first else ("python", "rust")
    rights = BASE_RIGHTS if args.no_menu_right else BASE_RIGHTS | CREATE_MENU
    with isolated(fixture, args.plain, args.warm_menu, rights) as (owner, (name, window, menu_items)):
        assert window["pid"] == owner
        for engine in order:
            with isolated(measure, engine, name, window, rights) as (_, (snapshots, summary)):
                trees[engine] = snapshots
                metrics[engine] = {"nodes": snapshots["full"]["node_count"], **summary}
    python, rust = trees["python"], trees["rust"]
    tree = python["full"]
    assert tree == python["exact"] and not tree["truncated"] and not tree["warnings"]
    assert tree["node_count"] >= 37, tree["node_count"]
    assert python["root"]["truncated"] and python["root"]["node_count"] == 1
    assert python["limited"]["truncated"] and python["limited"]["node_count"] == 4
    assert any(n["name"] == LABEL + "0" for n in tree["root"]["children"])
    matched = [case for case in python if python[case] == rust[case]]
    print(json.dumps({"windows": platform.version(), "cpython": platform.python_version(), "samples": SAMPLES,
                      "plain": args.plain, "menu_items_if_warmed": menu_items, "no_menu_right": args.no_menu_right,
                      "first": order[0], "matched": matched,
                      "pid_mismatch": "CONTROL_UNAVAILABLE", **metrics}), flush=True)
    for case in python:
        assert python[case] == rust[case], (case, list(differences(python[case], rust[case]))[:10])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O to keep the verification checks enabled.")
    main()
