"""Isolated Agent transport fixture. Its desktop data is never Windows evidence."""

from contextlib import nullcontext
from pathlib import Path
import sys
from threading import Event
import time

from openpilot_runtime import __main__ as runtime_entry
from openpilot_runtime.app import create_app
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.model_provider import ModelProviderService, ModelStore
from openpilot_runtime.windows_uia import DesktopError, check_precondition


class NoCredentials:
    def get(self, reference):
        raise AssertionError("Agent must not read model credentials")


class Desktop:
    def __init__(self):
        self.value = "initial"
        self.calls = 0
        self.input_stamp = None

    def list_windows(self, title, max_windows):
        return {"windows": [self.window()], "truncated": False}

    def window(self):
        return {"title": "Fixture", "hwnd": 9, "pid": 20, "bounds": self.bounds()}

    @staticmethod
    def bounds():
        return {"left": 0, "top": 0, "right": 100, "bottom": 100, "width": 100, "height": 100}

    def control(self, runtime_id):
        return {"control_type": "EditControl", "name": str(self.calls), "automation_id": "1", "class_name": "Fixture",
                "bounds": self.bounds(), "runtime_id": runtime_id, "children": []}

    def inspect(self, target, max_depth, max_nodes):
        return {"window": self.window(), "root": self.control([42, 1]), "node_count": 1, "truncated": False, "warnings": []}

    def capabilities(self, target, control):
        return {"window": self.window(), "control": self.control(control["runtime_id"]), "exists": True,
                "current_value": self.value, "value_truncated": False, "is_enabled": True,
                "is_read_only": False, "is_password": False, "allowed_operations": ["invoke", "set-value"],
                "patterns": {"ValuePattern": True, "InvokePattern": True, "TextPattern": False,
                             "SelectionPattern": False, "TogglePattern": False, "ExpandCollapsePattern": False},
                "pattern_errors": []}

    def set_value(self, target, control, value, *, precondition=None, input_stamp=None):
        if precondition is not None:
            def read_identity():
                node = self.control(control["runtime_id"])
                identity = {"name": node["name"], "automation_id": node["automation_id"]}
                if "window_title" in precondition["field_identity"]:
                    identity.update(window_title=self.window()["title"], control_type=node["control_type"])
                return identity

            check_precondition(precondition, {"control": control, "property": "value", "expected": value},
                               lambda: self.value, read_identity=read_identity)
        if value == "reject":
            raise DesktopError("CONTROL_READ_ONLY", 422, "The fixture is read only.")
        self.input_stamp = input_stamp
        self.calls += 1
        if value == "block":
            Event().wait()
        if value == "late":
            time.sleep(0.3)
        if value == "fault":
            raise RuntimeError("private-fixture-detail")
        self.value = value
        return {"operation": "set-value", "verification_status": "UNKNOWN" if value == "unknown" else "VERIFIED",
                "action_performed": True, "work_may_continue": False,
                "observed": {"property": "value", "value": value}, "diagnostics": []}

    def invoke(self, target, control, verification=None, *, precondition=None, input_stamp=None):
        if precondition is not None:
            check_precondition(precondition, verification, lambda: True if verification["property"] == "is_enabled" else self.value)
        self.input_stamp = input_stamp
        self.calls += 1
        return {"operation": "invoke", "verification_status": "UNKNOWN", "action_performed": True,
                "work_may_continue": False, "observed": None, "diagnostics": []}


if __name__ == "__main__":
    shared = ModelStore(Path(sys.argv[1]) / "models.sqlite3")
    backend = Desktop()
    runtime_entry.create_app = lambda token: create_app(token,
        model_service=ModelProviderService(shared, NoCredentials()),
        desktop_worker=DesktopWorker(lambda: nullcontext(backend)))
    raise SystemExit(runtime_entry.main())
