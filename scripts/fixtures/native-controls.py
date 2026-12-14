"""Real Win32 controls for UIA acceptance, with no third-party GUI dependency.

This is a test-owned application, not a mock UIA provider. Windows supplies the
Edit/Value and Button/Invoke providers. Closing stdin closes only this window.
"""

import ctypes as c
from ctypes import wintypes as w
import json
import os
from threading import Thread

u = c.WinDLL("user32", use_last_error=True)
k = c.WinDLL("kernel32", use_last_error=True)
LRESULT = c.c_ssize_t
WNDPROC = c.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASS(c.Structure):
    _fields_ = [
        ("style", w.UINT), ("proc", WNDPROC), ("cls_extra", c.c_int), ("wnd_extra", c.c_int),
        ("instance", w.HINSTANCE), ("icon", w.HICON), ("cursor", w.HANDLE),
        ("background", w.HBRUSH), ("menu", w.LPCWSTR), ("name", w.LPCWSTR),
    ]


def bind(dll, name, args, result):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


default = bind(u, "DefWindowProcW", (w.HWND, w.UINT, w.WPARAM, w.LPARAM), LRESULT)
create = bind(u, "CreateWindowExW", (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
    c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p), w.HWND)
post = bind(u, "PostMessageW", (w.HWND, w.UINT, w.WPARAM, w.LPARAM), w.BOOL)
set_text = bind(u, "SetWindowTextW", (w.HWND, w.LPCWSTR), w.BOOL)
destroy = bind(u, "DestroyWindow", (w.HWND,), w.BOOL)
quit_loop = bind(u, "PostQuitMessage", (c.c_int,), None)
instance = bind(k, "GetModuleHandleW", (w.LPCWSTR,), w.HMODULE)(None)
register = bind(u, "RegisterClassW", (c.POINTER(WNDCLASS),), w.ATOM)
get_message = bind(u, "GetMessageW", (c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT), w.BOOL)
translate = bind(u, "TranslateMessage", (c.POINTER(w.MSG),), w.BOOL)
dispatch = bind(u, "DispatchMessageW", (c.POINTER(w.MSG),), LRESULT)

status_window = None
invocations = 0


@WNDPROC
def window_proc(hwnd, message, wp, lp):
    global invocations
    if message == 0x0111 and wp & 0xFFFF == 103 and wp >> 16 == 0:  # WM_COMMAND / BN_CLICKED
        invocations += 1
        set_text(status_window, f"Invoked:{invocations}")
        return 0
    if message == 0x0010:  # WM_CLOSE
        destroy(hwnd)
        return 0
    if message == 0x0002:  # WM_DESTROY
        quit_loop(0)
        return 0
    return default(hwnd, message, wp, lp)


title = f"OpenPilot-Native-Control-{os.getpid()}"
wc = WNDCLASS(0, window_proc, 0, 0, instance, None, None, 6, None, title)
if not register(c.byref(wc)):
    raise c.WinError(c.get_last_error())
window = create(0, title, title, 0x10CF0000, 140, 140, 540, 300, None, None, instance, None)
if not window:
    raise c.WinError(c.get_last_error())
for cls, label, identifier, y, style in [
    ("EDIT", "", 101, 20, 0x00800080),
    ("EDIT", "read-only fixture", 102, 65, 0x00800880),
    ("BUTTON", "Invoke verification", 103, 110, 0),
    ("STATIC", "Invoked:0", 104, 155, 0),
]:
    child = create(0, cls, label, 0x50000000 | style, 20, y, 470, 32, window, identifier, instance, None)
    if not child:
        raise c.WinError(c.get_last_error())
    if identifier == 104:
        status_window = child


def close_on_eof():
    import sys
    sys.stdin.buffer.read()
    post(window, 0x0010, 0, 0)


Thread(target=close_on_eof, daemon=True).start()
print(json.dumps({"hwnd": window, "pid": os.getpid(), "title": title}), flush=True)
msg = w.MSG()
while (code := get_message(c.byref(msg), None, 0, 0)) > 0:
    translate(c.byref(msg))
    dispatch(c.byref(msg))
if code < 0:
    raise c.WinError(c.get_last_error())
