"""Tool boundaries use fabricated UIA records and never operate a real desktop."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
from threading import Event
from uuid import uuid4

import pytest

from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import CAPABILITIES, INSPECT, INVOKE, LIST, PATTERNS, SET_VALUE, ToolRegistry
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.windows_uia import DesktopError

TARGET = {"hwnd": 9, "pid": 20}
CONTROL = {"runtime_id": [42, 1]}
BASE = {"target": TARGET, "control": CONTROL}
BOUNDS = {"left": 0, "top": 0, "right": 100, "bottom": 80, "width": 100, "height": 80}
WINDOW = {**TARGET, "title": "Fabricated desktop fixture", "bounds": BOUNDS}
NODE = {"control_type": "EditControl", "name": "Fixture", "automation_id": "fixture", "class_name": "Edit",
        "bounds": BOUNDS, "children": [], **CONTROL}


def capabilities(value="after", **changes):
    return {"window": WINDOW, "control": NODE, "exists": True, "patterns": {name: True for name in PATTERNS},
            "allowed_operations": ["invoke", "set-value"], "is_enabled": True, "is_read_only": False,
            "is_password": False, "current_value": value, "value_truncated": False, "pattern_errors": [], **changes}


def action(operation="set-value", status="VERIFIED", value="after", **changes):
    return {"operation": operation, "verification_status": status, "action_performed": True, "work_may_continue": False,
            "observed": {"property": "value", "value": value}, "diagnostics": [], **changes}


class FakeWorker:
    def __init__(self, outcome):
        self.outcome, self.calls = outcome, []

    def submit(self, request_id, operation, arguments):
        self.calls.append((request_id, operation, deepcopy(arguments)))
        future = Future()
        future.set_result(self.outcome)
        return future


def test_registry_defines_only_five_reviewed_tools_and_detaches_contracts():
    registry = ToolRegistry()
    definitions = registry.list_definitions()
    assert [item["tool_id"] for item in definitions] == [LIST, INSPECT, CAPABILITIES, INVOKE, SET_VALUE]
    for definition in definitions:
        assert "request_id" not in definition["input_schema"]["properties"]
        assert "request_id" not in definition["input_schema"].get("required", [])
        assert definition["input_schema"]["additionalProperties"] is False
        assert definition["output_schema"] and definition["timeout"] == 4000
        assert definition["risk_level"] == ("HIGH" if definition["tool_id"] in (INVOKE, SET_VALUE) else "LOW")
    definitions[-1]["input_schema"]["properties"].clear()
    assert "value" in registry.get(SET_VALUE).input_schema["properties"]
    with pytest.raises(AgentError, match="not registered"):
        registry.get("powershell.execute")


@pytest.mark.parametrize(("tool_id", "inputs", "outcome", "operation"), [
    (LIST, {}, {"windows": [WINDOW], "truncated": False}, "list"),
    (INSPECT, {"target": TARGET}, {"window": WINDOW, "root": NODE, "node_count": 1, "truncated": False, "warnings": []}, "inspect"),
    (CAPABILITIES, BASE, capabilities(), "capabilities"),
    (INVOKE, {**BASE, "verification": {"control": CONTROL, "property": "value", "expected": "after"}}, action("invoke"), "invoke"),
    (SET_VALUE, {**BASE, "value": "after"}, action(), "set-value"),
])
def test_five_tools_dispatch_exact_worker_operations_without_http(tool_id, inputs, outcome, operation):
    worker, request_id = FakeWorker(outcome), str(uuid4())
    executor = ToolExecutor(worker)
    submitted = []
    result = executor.execute(tool_id, deepcopy(inputs), request_id, on_submitted=lambda: submitted.append(True))
    assert result["status"] == "SUCCEEDED" and result["verification_status"] == "VERIFIED"
    assert result["executed"] is True and result["work_may_continue"] is False
    assert len(worker.calls) == 1 and submitted == [True]
    assert worker.calls[0][0:2] == (request_id, operation)
    assert "request_id" not in worker.calls[0][2] and "timeout_ms" not in worker.calls[0][2]


@pytest.mark.parametrize("inputs", [
    {**BASE, "value": "after", "request_id": str(uuid4())},
    {**BASE, "value": "after", "authorization_id": "caller-cannot-inject"},
    {**BASE, "value": "after", "target": {"title": "Cannot select a mutable action target"}},
    {**BASE, "value": "after", "control": {"runtime_id": [True]}},
    {**BASE, "value": "after", "timeout_ms": "50"},
    {**BASE, "value": "x" * 1025}, {**BASE, "value": "\ud800"}, {**BASE, "value": "a\0b"},
    {**BASE, "value": "after", "function": "os.system"},
])
def test_schema_rejection_occurs_before_native_dispatch_and_releases_admission(inputs):
    worker, released = FakeWorker(action()), []
    with pytest.raises(AgentError) as invalid:
        ToolExecutor(worker).execute(SET_VALUE, inputs, str(uuid4()), on_submitted=lambda: released.append(True))
    assert invalid.value.code == "INVALID_TOOL_INPUT"
    assert worker.calls == [] and released == [True]
    assert "os.system" not in str(invalid.value)


def test_normalization_applies_original_defaults_and_detaches_caller_objects():
    executor = ToolExecutor(FakeWorker(action()))
    inputs = deepcopy({**BASE, "value": "😀" * 1024})
    normalized = executor.validate(SET_VALUE, inputs)
    assert normalized["timeout_ms"] == 4000
    inputs["control"]["runtime_id"].append(2)
    assert normalized["control"] == CONTROL
    assert executor.validate(LIST, {}) == {"timeout_ms": 4000, "title": None, "max_windows": 100}
    assert executor.risk_level(SET_VALUE) == "HIGH"


@pytest.mark.parametrize(("outcome", "status", "executed"), [
    (DesktopError("CONTROL_READ_ONLY", 422, "private native error"), "FAILED", False),
    (DesktopError("UIA_FAILED", 502, "private native error", uncertain=True), "UNKNOWN", None),
    (action(status="FAILED", value="different"), "FAILED", True),
    (action(status="UNKNOWN", observed=None), "UNKNOWN", True),
    (action(value="forged verification"), "UNKNOWN", None),
    ({"verification_status": "VERIFIED", "secret": "private native error"}, "UNKNOWN", None),
])
def test_action_failures_preserve_uncertainty_without_exposing_exception_text(outcome, status, executed):
    result = ToolExecutor(FakeWorker(outcome)).execute(SET_VALUE, {**BASE, "value": "after"}, str(uuid4()))
    assert result["status"] == status and result["executed"] is executed
    assert "private native error" not in str(result)


def test_invoke_without_native_verification_cannot_become_verified():
    worker = FakeWorker(action("invoke", "UNKNOWN", observed=None))
    result = ToolExecutor(worker).execute(INVOKE, BASE, str(uuid4()))
    assert result["status"] == "UNKNOWN" and len(worker.calls) == 1


def test_timeout_keeps_the_same_worker_busy_and_late_result_can_be_registered_after_completion():
    entered, release = Event(), Event()
    calls = []

    class Desktop:
        def set_value(self, **arguments):
            calls.append(arguments)
            entered.set()
            release.wait(3)
            return action()

    worker = DesktopWorker(lambda: nullcontext(Desktop()))
    executor, request_id = ToolExecutor(worker), str(uuid4())
    try:
        submitted = []
        result = executor.execute(SET_VALUE, {**BASE, "value": "after", "timeout_ms": 50}, request_id,
                                  on_submitted=lambda: submitted.append(True))
        assert entered.is_set() and submitted == [True]
        assert result["status"] == "UNKNOWN" and result["work_may_continue"] is True
        assert executor.is_active(request_id)
        busy = executor.execute(SET_VALUE, {**BASE, "value": "after"}, str(uuid4()))
        assert busy["status"] == "FAILED" and busy["executed"] is False and busy["error"]["code"] == "UIA_BUSY"
        duplicate = executor.execute(SET_VALUE, {**BASE, "value": "after"}, request_id)
        assert duplicate["status"] == "UNKNOWN" and duplicate["error"]["code"] == "DUPLICATE_REQUEST"
        release.set()
        # A result may arrive before the Controller has persisted timeout and registered.
        executor._pending[request_id].future.result(timeout=2)
        late = []
        assert executor.on_late_result(request_id, late.append)
        assert late[0]["status"] == "SUCCEEDED" and not executor.is_active(request_id)
        assert not executor.on_late_result(request_id, late.append) and len(calls) == 1
    finally:
        release.set()
        worker.close()


def test_admission_callback_runs_before_waiting_for_native_result():
    future, admitted = Future(), Event()

    class PendingWorker:
        def submit(self, *_args):
            return future

    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(ToolExecutor(PendingWorker()).execute, SET_VALUE, {**BASE, "value": "after"},
                           str(uuid4()), on_submitted=admitted.set)
        assert admitted.wait(1) and not call.done()
        future.set_result(action())
        assert call.result(timeout=1)["status"] == "SUCCEEDED"


@pytest.mark.parametrize(("property_name", "expected", "changes", "status"), [
    ("value", "after", {}, "SUCCEEDED"), ("value", "different", {}, "FAILED"),
    ("value", "after", {"value_truncated": True}, "UNKNOWN"),
    ("value", "after", {"current_value": None}, "UNKNOWN"),
    ("is_enabled", True, {}, "SUCCEEDED"),
    ("is_enabled", False, {}, "FAILED"),
])
def test_independent_verification_only_reads_fresh_complete_value_or_enabled(property_name, expected, changes, status):
    worker = FakeWorker(capabilities(**changes))
    step = {"tool_id": SET_VALUE, "input": {**BASE, "value": "after"},
            "verification": {"control": CONTROL, "property": property_name, "expected": expected}}
    result = ToolExecutor(worker).verify(step, str(uuid4()))
    assert result["status"] == status and result["executed"] is True
    assert worker.calls[0][1] == "capabilities" and len(worker.calls) == 1
    assert "value" not in worker.calls[0][2] and result["output"] is not None
    if status == "SUCCEEDED":
        assert result["evidence"]["fresh"] and result["evidence"]["observed"] == expected


@pytest.mark.parametrize("condition", [
    {"control": CONTROL, "property": "name", "expected": "after"},
    {"control": CONTROL, "property": "toggle_state", "expected": "On"},
    {"control": CONTROL, "property": "expand_collapse_state", "expected": "Expanded"},
    {"control": CONTROL, "property": "is_enabled", "expected": "true"},
    {"control": CONTROL, "property": "value", "expected": "after", "target": {"hwnd": 99, "pid": 20}},
    {"control": CONTROL, "property": "value", "expected": "after", "risk_level": "LOW"},
])
def test_unsupported_final_verification_is_rejected_before_reading_or_repeating_actions(condition):
    worker = FakeWorker(capabilities())
    with pytest.raises(AgentError) as unsupported:
        ToolExecutor(worker).verify({"tool_id": INVOKE, "input": BASE, "verification": condition}, str(uuid4()))
    assert unsupported.value.code == "UNSUPPORTED_VERIFICATION" and worker.calls == []


def test_set_value_verification_is_derived_from_the_immutable_prepared_input():
    executor = ToolExecutor(FakeWorker(capabilities()))
    condition = executor.normalize_verification(SET_VALUE, {**BASE, "value": "after"})
    assert condition == {**BASE, "property": "value", "expected": "after"}
    assert executor.normalize_verification(LIST, {}) is None
    assert executor.normalize_verification(INVOKE, BASE) is None


def test_native_invoke_name_condition_does_not_fabricate_supported_independent_final_verification():
    inputs = {**BASE, "verification": {"control": CONTROL, "property": "name", "expected": "Changed"}}
    worker = FakeWorker(action("invoke", observed={"property": "name", "value": "Changed"}))
    executor = ToolExecutor(worker)
    assert executor.normalize_verification(INVOKE, inputs) is None
    assert executor.execute(INVOKE, inputs, str(uuid4()))["status"] == "SUCCEEDED"
    with pytest.raises(AgentError):
        executor.verify({"tool_id": INVOKE, "input": inputs}, str(uuid4()))
    assert len(worker.calls) == 1


def test_verification_timeout_late_callback_contains_goal_comparison_not_just_a_snapshot():
    future = Future()

    class PendingWorker:
        def submit(self, *_args):
            return future

    executor, request_id = ToolExecutor(PendingWorker()), str(uuid4())
    step = {"tool_id": SET_VALUE, "input": {**BASE, "value": "after", "timeout_ms": 50}}
    result = executor.verify(step, request_id)
    assert result["status"] == "UNKNOWN" and executor.is_active(request_id)
    late = []
    executor.on_late_result(request_id, late.append)
    future.set_result(capabilities("different"))
    assert late[0]["status"] == "FAILED" and late[0]["evidence"]["observed"] == "different"


def test_readback_target_identity_and_password_guards_cannot_create_verification_evidence():
    for outcome in (capabilities(control={**NODE, "runtime_id": [999]}),
                    capabilities(window={**WINDOW, "pid": 99}),
                    capabilities(is_password=True, current_value=None, allowed_operations=[])):
        result = ToolExecutor(FakeWorker(outcome)).verify({"tool_id": SET_VALUE, "input": {**BASE, "value": "after"}}, str(uuid4()))
        assert result["verification_status"] == "UNKNOWN" and result["evidence"] is None
