"""AG-09 only. The real Electron supervisor starts this file via -m in the fixture app."""

import json
import os
from pathlib import Path
import sys

if __name__ != "__main__" or sys.platform != "win32":
    raise RuntimeError("Run via test:compare:live on Windows")

# Use the product package, not this same-named test entry, for all imports.
root = Path(__file__).resolve().parents[4]
sys.path[:1] = [str(root / "runtime"), str(root / "scripts" / "fixtures")]

from openpilot_runtime import __main__ as runtime, windows_uia
from openpilot_runtime.app import create_app
from openpilot_runtime.desktop_worker import DesktopWorker
from live_model import isolated_models

profile = Path(os.environ["LOCALAPPDATA"])
os.environ["LOCALAPPDATA"] = os.environ.pop("OPENPILOT_LIVE_LOCALAPPDATA")


def audit(event):
    # Counters only. No provider payload, credentials, titles or document content.
    with (profile / "audit.txt").open("a", encoding="ascii") as trace:
        print(event, file=trace)


class OwnedWindows(windows_uia._Win32Windows):
    """All lookups, even enumeration with no title, go through describe."""

    def __init__(self):
        super().__init__()
        scope = json.loads((profile / "scope.json").read_text(encoding="utf-8"))
        self.titles = {row["hwnd"]: row["title"] for row in scope["windows"]}
        self.owner = scope["pid"]

    def describe(self, hwnd):
        if hwnd not in self.titles:
            return None
        window = super().describe(hwnd)
        if window and window["pid"] == self.owner and window["title"] == self.titles[hwnd]:
            return window
        return None


class ReadOnlyDesktop(windows_uia.WindowsUIA):
    def compare_values(self, left, right):
        result = super().compare_values(left, right)
        audit("comparison")
        return result

    def invoke(self, **kwargs):
        audit("blocked_write")
        raise windows_uia.DesktopError("ACCESS_DENIED", 403, "Read-only acceptance.")

    set_value = invoke


def isolated_app(token):
    try:
        service, adapter = isolated_models(audit)
    except Exception:
        raise RuntimeError("Check the local planning channel configuration.") from None
    return create_app(token, desktop_worker=DesktopWorker(ReadOnlyDesktop),
                      model_service=service, model_adapter=adapter)


windows_uia._Win32Windows = OwnedWindows
runtime.create_app = isolated_app
raise SystemExit(runtime.main())
