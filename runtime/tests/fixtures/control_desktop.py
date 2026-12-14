"""Real Runtime transport with a deterministic test backend, never Windows evidence."""

from contextlib import nullcontext
from threading import Event

from openpilot_runtime import __main__ as runtime_entry
from openpilot_runtime.app import create_app
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.windows_uia import DesktopError


class FixtureDesktop:
    def __init__(self):
        self.calls = 0

    def list_windows(self, title, max_windows):
        return {"windows": [], "truncated": False}

    def inspect(self, target, max_depth, max_nodes):
        raise DesktopError("WINDOW_NOT_FOUND", 404, "No fixture window.")

    def capabilities(self, target, control):
        return {
            "window": {"title": "Fixture", "hwnd": target["hwnd"], "pid": target["pid"], "bounds": {"left": 0, "top": 0, "right": 100, "bottom": 100, "width": 100, "height": 100}},
            "control": {"control_type": "EditControl", "name": "Fixture", "automation_id": "1", "class_name": "Fixture", "bounds": {"left": 0, "top": 0, "right": 100, "bottom": 30, "width": 100, "height": 30}, "runtime_id": control["runtime_id"], "children": []},
            "exists": True,
            "patterns": {"InvokePattern": True, "ValuePattern": True, "TextPattern": False, "SelectionPattern": False, "TogglePattern": False, "ExpandCollapsePattern": False},
            "allowed_operations": ["invoke", "set-value"], "is_enabled": True, "is_password": False,
            "is_read_only": False, "current_value": str(self.calls), "value_truncated": False, "pattern_errors": [],
        }

    def invoke(self, target, control, verification=None):
        self.calls += 1
        return {
            "operation": "invoke", "verification_status": "UNKNOWN", "action_performed": True,
            "work_may_continue": False, "observed": None,
            "diagnostics": [{"code": "NO_VERIFICATION_CONDITION", "message": "No expected state supplied."}],
        }

    def set_value(self, target, control, value):
        if value == "reject":
            raise DesktopError("CONTROL_READ_ONLY", 422, "Fixture control is read-only.")
        self.calls += 1
        if value == "block":
            Event().wait()
        if value == "provider-failure":
            raise RuntimeError("private test provider value must not leak")
        status = "UNKNOWN" if value == "unknown" else "VERIFIED"
        return {
            "operation": "set-value", "verification_status": status, "action_performed": True,
            "work_may_continue": False,
            "observed": {"property": "value", "value": value} if status == "VERIFIED" else None,
            "diagnostics": [{"code": "TEST_RESULT", "message": "Deterministic transport test result."}],
        }


if __name__ == "__main__":
    runtime_entry.create_app = lambda token: create_app(
        token, desktop_worker=DesktopWorker(lambda: nullcontext(FixtureDesktop()))
    )
    raise SystemExit(runtime_entry.main())
