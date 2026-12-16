"""Unicode text only. Authorize the complete replacement before clearing the clipboard."""

import ctypes as c
from ctypes import wintypes as w
from hashlib import sha256

from ..windows_uia import DesktopError, _bind, _Win32Windows


def clipboard(text=None, *, guard=None, fingerprint=False):
    _Win32Windows().require_default_desktop()
    user, kernel = c.WinDLL("user32"), c.WinDLL("kernel32")
    get = _bind(user, "GetClipboardData", (w.UINT,), w.HANDLE)
    put = _bind(user, "SetClipboardData", (w.UINT, w.HANDLE), w.HANDLE)
    lock = _bind(kernel, "GlobalLock", (w.HANDLE,), c.c_void_p)
    unlock = _bind(kernel, "GlobalUnlock", (w.HANDLE,), w.BOOL)
    size = _bind(kernel, "GlobalSize", (w.HANDLE,), c.c_size_t)
    sequence = _bind(user, "GetClipboardSequenceNumber", (), w.DWORD)
    memory = owner = None
    if text is not None:
        create = _bind(user, "CreateWindowExW", (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int,
                       c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p), w.HWND)
        owner = create(0, "STATIC", "", 0, 0, 0, 0, 0, -3, None, None, None)
        if not owner:
            raise OSError()
    try:
        if not user.OpenClipboard(w.HWND(owner)):
            raise DesktopError("CLIPBOARD_BUSY", 409, "Clipboard is busy.")
        try:
            if text is not None:
                raw = (text + "\0").encode("utf-16-le")
                alloc = _bind(kernel, "GlobalAlloc", (w.UINT, c.c_size_t), w.HANDLE)
                memory = alloc(2, len(raw))
                pointer = lock(memory) if memory else None
                if not pointer:
                    raise OSError()
                c.memmove(pointer, raw, len(raw))
                unlock(memory)
                guard()
                if not user.EmptyClipboard():
                    raise OSError()
                if not put(13, memory):
                    raise DesktopError("CLIPBOARD_WRITE_UNCERTAIN", 409, "Clipboard changed.", uncertain=True)
                memory = None  # Ownership transferred to Windows.
            handle = get(13)
            length = size(handle) if handle else 0
            pointer = lock(handle) if 2 <= length <= 131072 else None
            if not pointer:
                raise DesktopError("CLIPBOARD_TEXT_UNAVAILABLE", 409, "No bounded text.", uncertain=text is not None)
            try:
                value = c.wstring_at(pointer, length // 2).partition("\0")[0]
            finally:
                unlock(handle)
            if text is not None and value != text:
                raise DesktopError("CLIPBOARD_WRITE_UNCERTAIN", 409, "Readback mismatch.", uncertain=True)
            if text is not None or fingerprint:
                return {"sequence": sequence(), "sha256": sha256(value.encode()).hexdigest()}
            return {"sequence": sequence(), "text": value}
        finally:
            user.CloseClipboard()
    finally:
        if memory:
            kernel.GlobalFree(w.HANDLE(memory))
        if owner:
            user.DestroyWindow(w.HWND(owner))
