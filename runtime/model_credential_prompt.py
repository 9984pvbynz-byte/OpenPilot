"""One-shot Windows password dialog. Main owns both anonymous pipes; this is not a Runtime route."""

import ctypes as c
from ctypes import wintypes as w
import json
import os
from struct import pack
import sys
from threading import Thread
from urllib.parse import quote


IDOK, IDCANCEL, KEY, HINT = 1, 2, 1001, 1002
WM_INITDIALOG, WM_COMMAND, WM_CLOSE = 0x110, 0x111, 0x10
MAX_KEY = 2048
DLGPROC = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
user = c.WinDLL("user32", use_last_error=True)


def bind(name, args, result):
    fn = getattr(user, name)
    fn.argtypes, fn.restype = args, result
    return fn


show = bind("DialogBoxIndirectParamW", (w.HINSTANCE, c.c_void_p, w.HWND, DLGPROC, w.LPARAM), c.c_ssize_t)
end = bind("EndDialog", (w.HWND, c.c_ssize_t), w.BOOL)
get_text = bind("GetDlgItemTextW", (w.HWND, c.c_int, w.LPWSTR, c.c_int), w.UINT)
set_text = bind("SetDlgItemTextW", (w.HWND, c.c_int, w.LPCWSTR), w.BOOL)
get_item = bind("GetDlgItem", (w.HWND, c.c_int), w.HWND)
focus = bind("SetFocus", (w.HWND,), w.HWND)
set_owner = bind("SetWindowLongPtrW" if c.sizeof(w.HWND) == 8 else "SetWindowLongW",
                 (w.HWND, c.c_int, c.c_ssize_t), c.c_ssize_t)
get_owner = bind("GetWindow", (w.HWND, w.UINT), w.HWND)


def wide(value):
    return (value + "\0").encode("utf-16-le")


def dialog_template(provider, url):
    # DLGTEMPLATE; units and the system dialog manager provide DPI scaling and keyboard navigation.
    static, edit, button = 0x82, 0x81, 0x80
    tab, border, readonly, multiline, scroll = 0x10000, 0x800000, 0x800, 4, 0x200000
    password, autoscroll = 0x20, 0x80
    items = [
        (static, 101, 12, 10, 306, 12, 0, f"请核对接收密钥的服务地址  ·  {provider}"),
        (edit, 102, 12, 25, 306, 31, readonly | multiline | border | scroll, url),
        (static, 103, 12, 65, 306, 12, 0, "API Key"),
        (edit, KEY, 12, 79, 306, 17, password | autoscroll | tab | border, ""),
        (static, HINT, 12, 102, 306, 23, 0, "保存到本机 Windows 凭据管理器。保存时不会请求模型服务。"),
        (button, IDOK, 191, 129, 65, 18, tab | 1, "保存密钥"),
        (button, IDCANCEL, 262, 129, 56, 18, tab, "取消"),
    ]
    # WS_POPUP | WS_CAPTION | WS_SYSMENU | DS_CENTER | DS_MODALFRAME | DS_SETFONT
    buf = bytearray(pack("<IIHhhhhHH", 0x80C808C0, 0, len(items), 0, 0, 330, 158, 0, 0))
    buf += wide("OpenPilot · API Key") + pack("<H", 10) + wide("Microsoft YaHei UI")
    for cls, identifier, x, y, width, height, style, title in items:
        buf += bytes(-len(buf) % 4)  # DLGITEMTEMPLATE is DWORD-aligned.
        buf += pack("<IIhhhhHHH", 0x50000000 | style, 0, x, y, width, height, identifier, 0xFFFF, cls)
        buf += wide(title) + b"\0\0"
    return c.create_string_buffer(bytes(buf))


def prompt(owner, provider, url):
    secret = c.create_unicode_buffer(MAX_KEY + 2)

    @DLGPROC
    def on_message(hwnd, message, wp, _lp):
        if message == WM_INITDIALOG:
            # Owned, but do not disable another process's window if this helper is interrupted.
            set_owner(hwnd, -8, owner)  # GWLP_HWNDPARENT
            if get_owner(hwnd, 4) != owner:  # GW_OWNER
                return end(hwnd, -1)
            focus(get_item(hwnd, KEY))
            return 0
        if message == WM_CLOSE or (message == WM_COMMAND and wp & 0xFFFF == IDCANCEL):
            return end(hwnd, IDCANCEL)
        if message == WM_COMMAND and wp & 0xFFFF == IDOK:
            size = get_text(hwnd, KEY, secret, len(secret))
            if not 1 <= size <= MAX_KEY or any(not "!" <= secret[i] <= "~" for i in range(size)):
                set_text(hwnd, HINT, "请输入 1–2048 个可打印的 ASCII 字符，不要包含空格或换行。")
                focus(get_item(hwnd, KEY))
                return 1
            return end(hwnd, IDOK)
        return 0

    try:
        user.SetProcessDPIAware()
        template = dialog_template(provider, quote(url, safe=":/%[]@!$&'()*+,;=-._~"))
        result = show(None, template, None, on_message, 0)
        if result == IDOK:
            sys.stdout.buffer.write(secret.value.encode("ascii"))
            sys.stdout.buffer.flush()
            return 0
        return 2 if result == IDCANCEL else 1
    finally:
        c.memset(secret, 0, c.sizeof(secret))


def watch_parent():
    # Direct fd read avoids a buffered-reader lock during interpreter shutdown. Any more input
    # or EOF (including an Electron crash) invalidates the prompt, even under a venv launcher.
    try:
        os.read(sys.stdin.fileno(), 1)
    finally:
        os._exit(2)


if __name__ == "__main__":
    request = json.loads(sys.stdin.buffer.readline(16_384))
    Thread(target=watch_parent, daemon=True).start()
    sys.exit(prompt(int(request["owner"]), request["provider_id"], request["base_url"]))
