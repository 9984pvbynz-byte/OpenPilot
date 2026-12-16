"""No desktop or Rust build needed: subprocess tests use a private JSONL fixture."""

from contextlib import nullcontext
import ctypes
from ctypes import wintypes as w
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from openpilot_runtime import native_uia as native
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.windows_uia import DesktopError, WindowsUIA, _bind

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
BOUNDS = {"left": 0, "top": 1, "right": 3, "bottom": 5, "width": 3, "height": 4}
TARGET = {"hwnd": 234, "pid": 567}
WINDOW = {**TARGET, "title": "本地夹具", "bounds": BOUNDS}
NODE = {"control_type": "WindowControl", "name": "你好🌟", "class_name": "#32770",
        "automation_id": "1", "bounds": BOUNDS, "runtime_id": [42, -1], "children": []}
TREE = {"root": NODE, "truncated": False, "node_count": 1, "warnings": []}
ARGS = {"target": TARGET, "max_depth": 0, "max_nodes": 1}


def fixture_command(body):
    return (sys._base_executable, "-I", "-B", "-u", "-c", "import os,sys,time,json\n" + body)


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setenv("OPENPILOT_UIA_ENGINE", "rust")
    backend = WindowsUIA()
    backend._windows = SimpleNamespace(describe=lambda hwnd: WINDOW, find=lambda *a, **kw: [WINDOW])
    backend._ensure_uia = lambda: pytest.fail("An inspection must not silently retry via Python")
    try:
        yield backend
    finally:
        backend.native_inspector.close()


def test_default_and_preflight(monkeypatch, backend):
    monkeypatch.delenv("OPENPILOT_UIA_ENGINE")
    assert WindowsUIA().native_inspector is None
    assert backend.list_windows("本地", 2) == {"windows": [WINDOW], "truncated": False}
    with pytest.raises(DesktopError) as error:
        backend.inspect({**TARGET, "pid": 999}, 2, 4)
    assert error.value.code == "WINDOW_NOT_FOUND"
    assert backend.native_inspector._process is None


@pytest.mark.parametrize("data", [
    {**TREE, "window": WINDOW}, {**TREE, "node_count": 2}, {**TREE, "root": {**NODE, "value": "unwanted"}},
    {**TREE, "root": {**NODE, "children": [NODE]}, "node_count": 2},
    {**TREE, "root": {**NODE, "runtime_id": []}},
])
def test_strict_tree_and_requested_limits(data):
    with pytest.raises(ValueError):
        native._validate({"data": data}, WINDOW, 0, 500)
    with pytest.raises(ValueError):
        native._validate({"data": data}, WINDOW, 12, 1)


@WINDOWS
def test_fixed_request_unicode_no_secrets_process_reuse_and_eof(monkeypatch, backend):
    monkeypatch.setenv("OPENPILOT_SECRET_TEST", "fixture")
    monkeypatch.setattr(native, "_COMMAND", fixture_command(f"""
assert "OPENPILOT_SECRET_TEST" not in os.environ
for line in sys.stdin.buffer:
    assert json.loads(line) == {dict(op='inspect', **TARGET, max_nodes=1, max_depth=0)!r}
    sys.stdout.buffer.write({(json.dumps({'data': TREE}, ensure_ascii=False) + chr(10)).encode()!r})
"""))
    assert backend.inspect(**ARGS) == {**TREE, "window": WINDOW}
    child = backend.native_inspector._process
    assert backend.inspect({"title": WINDOW["title"]}, 0, 1) == {**TREE, "window": WINDOW}
    assert backend.native_inspector._process is child
    backend.native_inspector.close()
    assert child.poll() == 0


@WINDOWS
@pytest.mark.parametrize("reply,code", [
    ('{"error":"CONTROL_UNAVAILABLE"}', "CONTROL_UNAVAILABLE"),
    ('{"error":"UIA_UNAVAILABLE"}', "UIA_UNAVAILABLE"),
    ('{"error":"INVALID_REQUEST"}', "INVALID_REQUEST"),
    ('{"data":null}', "UIA_UNAVAILABLE"),
    ('not-json', "UIA_UNAVAILABLE"),
    ('x' * 300, "UIA_UNAVAILABLE"),
    (None, "UIA_UNAVAILABLE"),
])
def test_errors_and_exited_helper_are_not_retried(monkeypatch, backend, reply, code):
    monkeypatch.setattr(native, "_MAX_LINE", 200)
    output = f"print({reply!r})" if reply else "os._exit(8)"
    monkeypatch.setattr(native, "_COMMAND", fixture_command("input()\n" + output))
    with pytest.raises(DesktopError) as failure:
        backend.inspect(**ARGS)
    assert failure.value.code == code
    if code == "UIA_UNAVAILABLE":
        assert backend.native_inspector._process is None


@WINDOWS
def test_missing_release_build(monkeypatch, backend, tmp_path):
    monkeypatch.setattr(native, "_COMMAND", (tmp_path / "missing.exe",))
    with pytest.raises(DesktopError) as failure:
        backend.inspect(**ARGS)
    assert failure.value.code == "UIA_UNAVAILABLE"
    assert backend.native_inspector._job is backend.native_inspector._process is None


@WINDOWS
@pytest.mark.parametrize("shutdown", [True, False])
def test_stalled_helper_busy_deadline_and_shutdown(monkeypatch, backend, shutdown):
    monkeypatch.setattr(native, "_DEADLINE", 10 if shutdown else 0.5)
    monkeypatch.setattr(native, "_COMMAND", fixture_command("input()\ntime.sleep(30)"))
    worker = DesktopWorker(lambda: nullcontext(backend))
    try:
        result = worker.submit("first", "inspect", ARGS)
        deadline = monotonic() + 2
        while backend.native_inspector._process is None and monotonic() < deadline:
            sleep(0.005)
        child = backend.native_inspector._process
        assert child is not None
        with pytest.raises(TimeoutError):
            result.result(0.03)
        assert child.poll() is None
        with pytest.raises(DesktopError) as busy:
            worker.submit("second", "inspect", ARGS)
        assert busy.value.code == "UIA_BUSY"
        if shutdown:
            worker.close()
        error = result.result(2)
        assert error.code == ("UIA_STOPPING" if shutdown else "UIA_TIMEOUT") and error.uncertain
        assert child.poll() is not None
        if not shutdown:
            monkeypatch.setattr(native, "_COMMAND", fixture_command(f"input()\nprint({json.dumps({'data': TREE})!r})"))
            assert worker.submit("third", "inspect", ARGS).result(2) == {**TREE, "window": WINDOW}
    finally:
        worker.close()


@WINDOWS
def test_crashed_runtime_job_reaps_blocked_helper():
    # os._exit skips cleanup; the child ignores EOF. Keep its handle for an
    # independent OS-level wait rather than inferring exit from the parent.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = _bind(kernel, "OpenProcess", (w.DWORD, w.BOOL, w.DWORD), w.HANDLE)
    wait = _bind(kernel, "WaitForSingleObject", (w.HANDLE, w.DWORD), w.DWORD)
    close = _bind(kernel, "CloseHandle", (w.HANDLE,), w.BOOL)
    script = f"""
import os
from openpilot_runtime import native_uia as n
n._COMMAND = {fixture_command('time.sleep(10)')!r}
reader = n.NativeInspector()
print(reader._start().pid, flush=True)
input()
os._exit(7)
"""
    with subprocess.Popen([sys.executable, "-B", "-c", script], cwd=Path(__file__).parents[1],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as parent:
        handle = open_process(0x100000, False, int(parent.stdout.readline()))  # SYNCHRONIZE
        assert handle
        try:
            assert wait(handle, 0) == 258  # WAIT_TIMEOUT
            parent.communicate(b"exit\n", timeout=3)
            assert parent.returncode == 7
            assert wait(handle, 2000) == 0  # WAIT_OBJECT_0
        finally:
            close(handle)
