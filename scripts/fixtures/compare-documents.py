"""Owned read-only RichEdit documents. EOF checks and closes every original."""

import ctypes as c
from ctypes import wintypes as w
import json
import os
import sys
from threading import Thread
from uuid import uuid4

user = c.WinDLL("user32", use_last_error=True)
rich = c.WinDLL("Msftedit.dll")
thread_id = c.WinDLL("kernel32").GetCurrentThreadId()


def bind(name, result, *args):
    function = getattr(user, name)
    function.argtypes, function.restype = args, result
    return function


create = bind("CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
              c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
get_text = bind("GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
destroy = bind("DestroyWindow", w.BOOL, w.HWND)
post = bind("PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
get_message = bind("GetMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
dispatch = bind("DispatchMessageW", c.c_ssize_t, c.POINTER(w.MSG))


def close_on_eof():
    sys.stdin.buffer.read()
    post(thread_id, 0x0012, 0, 0)  # WM_QUIT, only our message loop


prefix = f"OpenPilot-{uuid4().hex[:12]}"
common = "龙门验收文本" * 1024 + "交付地点：杭州市"
windows, originals = [], []
try:
    suffixes = ["东区。", "西区。"]
    if "--distractor" in sys.argv:
        suffixes.append("南区。")
    for index, suffix in enumerate(suffixes):
        title = f"{prefix} - 文稿{index + 1}"
        window = create(0, "#32770", title, 0x10CF0000, 60 + (index % 2) * 470, 100 + (index // 2) * 290, 455, 275,
                        None, None, None, None)
        if not window:
            raise c.WinError(c.get_last_error())
        windows.append({"hwnd": window, "title": title, "suffix": suffix})
        text = common + suffix
        # A multiline RichEdit exposes TextPattern beyond the 4096-char Edit preview.
        editor = create(0, "RICHEDIT50W", text, 0x50800884, 10, 10, 410, 200,
                        window, 102, None, None)
        if not editor:
            raise c.WinError(c.get_last_error())
        originals.append((editor, text))
    Thread(target=close_on_eof, daemon=True).start()
    print(json.dumps({"prefix": prefix, "pid": os.getpid(), "windows": windows,
                      "first": len(common) + 1}), flush=True)
    msg = w.MSG()
    while (code := get_message(c.byref(msg), None, 0, 0)) > 0:
        dispatch(c.byref(msg))
    if code < 0:
        raise c.WinError(c.get_last_error())
    for editor, original in originals:
        buf = c.create_unicode_buffer(len(original) + 2)
        if get_text(editor, buf, len(buf)) != len(original) or buf.value != original:
            raise RuntimeError("An owned document was modified or closed during comparison")
finally:
    for row in windows:
        destroy(row["hwnd"])
