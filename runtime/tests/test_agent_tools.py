"""Tool boundaries use fabricated UIA records and never operate a real desktop."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
from threading import Event
from uuid import uuid4

import pytest

from openpilot_runtime import desktop_apps
from openpilot_runtime.agent import tool_executor
from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import CAPABILITIES, COMPARE, INSPECT, INVOKE, LIST, OPEN_APP, PATTERNS, QUOTE_TEXT, READ_TEXT, SET_VALUE, ToolRegistry
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.windows_uia import DesktopError
from test_uia_control import fixture_backend

TARGET = {"hwnd": 9, "pid": 20}
APP = {"app_id": "dingtalk"}
APP_STEP = {"tool_id": OPEN_APP, "input": APP, "verification": {"property": "app_window", **APP}}
APP_WINDOW = {**APP, **TARGET}
CONTROL = {"runtime_id": [42, 1]}
BASE = {"target": TARGET, "control": CONTROL}
SOURCE = {**BASE, "title": "Text"}
READ = {"source": SOURCE, "start": 0, "digest": "a" * 64}
SEGMENT = {"start": 1, "length": 4, "text": "原文🌱。", "digest": READ["digest"]}
QUOTATION = {"sources": [{"source": SOURCE, "digest": READ["digest"]}], "source_index": 0,
             "quote_start": 3, "quote": "🌱", "answer": "A seedling"}
CITATION = {"title": SOURCE["title"], "length": 4, "quote_start": 3, "quote": "🌱"}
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


def test_registry_defines_only_reviewed_tools_and_detaches_contracts():
    registry = ToolRegistry()
    definitions = [item for item in registry.list_definitions() if "entry" not in item]
    assert [item["tool_id"] for item in definitions] == [LIST, INSPECT, CAPABILITIES, INVOKE, SET_VALUE, COMPARE, READ_TEXT, QUOTE_TEXT, OPEN_APP]
    for definition in definitions:
        assert "request_id" not in definition["input_schema"]["properties"]
        assert "request_id" not in definition["input_schema"].get("required", [])
        assert definition["input_schema"]["additionalProperties"] is False
        assert definition["output_schema"] and definition["timeout"] == 4000
        assert definition["risk_level"] == ("HIGH" if definition["tool_id"] in (INVOKE, SET_VALUE, OPEN_APP) else "LOW")
    definitions[-1]["input_schema"]["properties"].clear()
    assert "app_id" in registry.get(OPEN_APP).input_schema["properties"]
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
    {**BASE, "value": "after", "input_stamp": 100},
    {**BASE, "value": "after", "precondition": {"control": CONTROL, "property": "value", "expected": "before"}},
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


def test_internal_precondition_is_bound_to_worker_job_before_dispatch_lock_releases():
    class Worker:
        def submit(self, request_id, operation, arguments):
            self.arguments = arguments
            future = Future()
            future.set_result(action())
            return future

    worker = Worker()
    baseline = {"control": deepcopy(CONTROL), "property": "value", "expected": "original"}
    ToolExecutor(worker).execute(SET_VALUE, {**BASE, "value": "after"}, str(uuid4()), precondition=baseline,
                                 on_submitted=lambda: baseline["control"]["runtime_id"].clear())
    assert worker.arguments["precondition"] == {"control": CONTROL, "property": "value", "expected": "original"}


def test_invalid_internal_precondition_fails_without_submitting_action():
    worker = FakeWorker(action())
    result = ToolExecutor(worker).execute(SET_VALUE, {**BASE, "value": "after"}, str(uuid4()),
                                         precondition={"control": CONTROL, "property": "value", "expected": None})
    assert worker.calls == [] and result["error"]["code"] == "PRECONDITION_UNAVAILABLE"
    assert result["executed"] is False and result["status"] == "FAILED"


@pytest.mark.parametrize("identity", [
    None, {"name": "field"}, {"name": "", "automation_id": " "}, {"name": "field", "automation_id": 1},
    {"name": "field", "automation_id": "id", "extra": True}, {"name": "field", "automation_id": "a" * 257},
    {"name": "field", "automation_id": "id", "control_type": "EditControl"},
    {"name": "field", "automation_id": "id", "window_title": "Fixture"},
])
def test_malformed_planned_field_never_reaches_the_worker(identity):
    worker = FakeWorker(action())
    baseline = {"control": CONTROL, "property": "value", "expected": "", "field_identity": identity}
    result = ToolExecutor(worker).execute(SET_VALUE, {**BASE, "value": "after"}, str(uuid4()), precondition=baseline)
    assert worker.calls == [] and result["error"]["code"] == "PRECONDITION_UNAVAILABLE"


@pytest.mark.parametrize(("attribute", "changed", "error"), [
    ("CurrentName", "城市", None),
    ("CurrentName", "地址", "PRECONDITION_CHANGED"),
    ("AutomationId", "other", "PRECONDITION_CHANGED"),
    ("CurrentName", "字" * 256 + "尾", "PRECONDITION_CHANGED"),
    ("stale_metadata", True, "PRECONDITION_UNAVAILABLE"),
    ("AutomationId", None, "PRECONDITION_UNAVAILABLE"),
])
def test_planned_write_rechecks_raw_identity_even_if_runtime_id_and_value_still_match(attribute, changed, error):
    backend, _, editor, _, _, _, pattern, _ = fixture_backend()
    editor.CurrentName = "字" * 256 if isinstance(changed, str) and len(changed) > 256 else "城市"
    state = backend.capabilities(**BASE)
    baseline = {"control": CONTROL, "property": "value", "expected": state["current_value"],
                "field_identity": {key: state["control"][key] for key in ("name", "automation_id")}}
    setattr(editor, attribute, changed)
    worker = DesktopWorker(lambda: nullcontext(backend))
    try:
        result = ToolExecutor(worker).execute(SET_VALUE, {**BASE, "value": "after"}, str(uuid4()), precondition=baseline, input_stamp=100)
    finally:
        worker.close()
    if error:
        assert result["error"]["code"] == error and result["executed"] is False
        assert pattern.calls == 0 and editor.value == ""
    else:
        assert result["status"] == "SUCCEEDED" and pattern.calls == 1 and editor.value == "after"


@pytest.mark.parametrize("change", [None, "title", "kind"])
def test_located_write_checks_window_and_kind_at_native_boundary(change):
    backend, _, editor, _, _, _, pattern, _ = fixture_backend()
    state = backend.capabilities(**BASE)
    identity = {key: state["control"][key] for key in ("name", "automation_id", "control_type")}
    identity["window_title"] = state["window"]["title"]
    baseline = {"control": CONTROL, "property": "value", "expected": "", "field_identity": identity}
    if change == "title":
        backend._windows.describe(BASE["target"]["hwnd"])["title"] = "Different"
    elif change == "kind":
        editor.ControlType = 99
    if change:
        with pytest.raises(DesktopError) as caught:
            backend.set_value(**BASE, value="after", precondition=baseline, input_stamp=100)
        assert caught.value.code == "PRECONDITION_CHANGED" and pattern.calls == 0
    else:
        backend.set_value(**BASE, value="after", precondition=baseline, input_stamp=100)
        assert pattern.calls == 1 and editor.value == "after"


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


@pytest.mark.parametrize("late", [True, False])
@pytest.mark.parametrize("key", ["name", "automation_id"])
def test_planned_field_readback_rejects_recycled_id_and_correct_value_even_if_late(key, late):
    future = Future()

    class PendingWorker:
        def submit(self, *_args):
            return future

    executor, request_id = ToolExecutor(PendingWorker()), str(uuid4())
    step = {"tool_id": SET_VALUE, "input": {**BASE, "value": "after", "timeout_ms": 50}}
    identity = {name: NODE[name] for name in ("name", "automation_id")}
    output = capabilities(control={**NODE, key: "other"})
    if not late:
        future.set_result(output)
    result = executor.verify(step, request_id, baseline=identity)
    if late:
        assert result["work_may_continue"]
        identity[key] = "other"  # The pending check must retain its own snapshot.
        received = []
        assert executor.on_late_result(request_id, received.append)
        future.set_result(output)
        result, = received
    assert result["status"] == "UNKNOWN" and result["error"]["code"] == "VERIFICATION_UNAVAILABLE"
    assert result["evidence"] is None


@pytest.mark.parametrize("change", [{"start": 2, "text": "文🌱。"}, {"length": 5}, {"digest": "b" * 64}])
def test_mismatched_segment_cannot_become_an_observation(change):
    result = ToolExecutor(FakeWorker({**SEGMENT, **change})).execute(READ_TEXT, READ, str(uuid4()))
    assert result["error"]["code"] == "INVALID_TOOL_RESPONSE" and result["output"] is None


@pytest.mark.parametrize("change", [{"title": "Other"}, {"quote_start": 2}, {"quote": "文"}, {"length": 2}])
def test_wrong_document_or_quote_cannot_become_evidence(change):
    result = ToolExecutor(FakeWorker({**CITATION, **change})).execute(QUOTE_TEXT, QUOTATION, str(uuid4()))
    assert result["error"]["code"] == "INVALID_TOOL_RESPONSE" and result["evidence"] is None


def test_late_citation_must_still_match_the_initial_read():
    future = Future()

    class PendingWorker:
        def submit(self, *_args):
            return future

    executor, request_id = ToolExecutor(PendingWorker()), str(uuid4())
    step = {"tool_id": QUOTE_TEXT, "input": {**QUOTATION, "timeout_ms": 50}}
    result = executor.verify(step, request_id, baseline=CITATION)
    assert result["status"] == "UNKNOWN" and result["work_may_continue"] and executor.is_active(request_id)
    late = []
    executor.on_late_result(request_id, late.append)
    future.set_result({**CITATION, "length": 5})
    assert late[0]["error"]["code"] == "TEXT_CHANGED" and late[0]["evidence"] is None
    assert late[0]["status"] == "UNKNOWN" and not executor.is_active(request_id)


def test_readback_target_identity_and_password_guards_cannot_create_verification_evidence():
    for outcome in (capabilities(control={**NODE, "runtime_id": [999]}),
                    capabilities(window={**WINDOW, "pid": 99}),
                    capabilities(is_password=True, current_value=None, allowed_operations=[])):
        result = ToolExecutor(FakeWorker(outcome)).verify({"tool_id": SET_VALUE, "input": {**BASE, "value": "after"}}, str(uuid4()))
        assert result["verification_status"] == "UNKNOWN" and result["evidence"] is None


@pytest.mark.parametrize("inputs", [
    {"app_id": "cmd.exe"}, {"app_id": "notepad file.txt"}, {**APP, "path": "app.exe"}, {**APP, "args": []},
    {**APP, "before_launch": "allow"}, {**APP, "launch_guard": "allow"},
    {**APP, "input_stamp": 100}, {**APP, "timeout_ms": 3999}, {**APP, "timeout_ms": 4000.0},
])
def test_app_input_rejects_custom_commands_and_internal_parameters(inputs):
    worker = FakeWorker(APP_WINDOW)
    with pytest.raises(AgentError) as rejected:
        ToolExecutor(worker).execute(OPEN_APP, inputs, str(uuid4()))
    assert rejected.value.code == "INVALID_TOOL_INPUT" and worker.calls == []


def test_open_app_uses_activity_guard_deduplicates_and_verifies_without_launching_again(monkeypatch):
    calls = []
    backend, *_ = fixture_backend()
    backend._focus_guarded = False  # No UIA client is needed for app launch.

    def open_app(app_id, *, before_launch):
        before_launch()
        calls.append(("launch", app_id))
        return APP_WINDOW

    def verify_app(app_id):
        calls.append(("observe", app_id))
        return APP_WINDOW

    monkeypatch.setattr(desktop_apps, "open_app", open_app)
    monkeypatch.setattr(desktop_apps, "verify_app", verify_app)
    worker = DesktopWorker(lambda: nullcontext(backend))
    executor, request_id = ToolExecutor(worker), str(uuid4())
    try:
        assert executor.validate(OPEN_APP, APP) == {**APP, "timeout_ms": 4000}
        assert executor.normalize_verification(OPEN_APP, APP) == APP_STEP["verification"]
        conflict = executor.execute(OPEN_APP, APP, str(uuid4()), input_stamp=99, launch_guard=lambda: None)
        assert conflict["executed"] is False and conflict["error"]["code"] == "DESKTOP_INPUT_CHANGED"
        result = executor.execute(OPEN_APP, APP, request_id, input_stamp=100, launch_guard=lambda: None)
        assert result["status"] == "SUCCEEDED" and result["output"] == APP_WINDOW
        duplicate = executor.execute(OPEN_APP, APP, request_id, input_stamp=100, launch_guard=lambda: None)
        assert duplicate["status"] == "UNKNOWN" and duplicate["error"]["code"] == "DUPLICATE_REQUEST"
        readback = executor.verify(APP_STEP, str(uuid4()), baseline=result["output"])
        assert readback["verification_status"] == "VERIFIED"
        assert readback["evidence"] == {"fresh": True, "property": "app_window", "observed": APP_WINDOW}
        assert calls == [("launch", "dingtalk"), ("observe", "dingtalk")]
    finally:
        worker.close()


def test_open_app_rejects_missing_or_expired_grant_before_any_effect(monkeypatch):
    worker = FakeWorker(APP_WINDOW)
    missing = ToolExecutor(worker).execute(OPEN_APP, APP, str(uuid4()))
    assert missing["error"]["code"] == "APP_GUARD_UNAVAILABLE" and not worker.calls
    calls = []
    backend, *_ = fixture_backend()

    def reject():
        calls.append("guard")
        raise DesktopError("AUTHORIZATION_EXPIRED", 409, "Expired during enumeration.")

    def open_app(app_id, *, before_launch):
        calls.append("enumerate")
        before_launch()
        calls.append("launch")
        return APP_WINDOW

    monkeypatch.setattr(desktop_apps, "open_app", open_app)
    worker = DesktopWorker(lambda: nullcontext(backend))
    try:
        # A stale input stamp would be rejected too; the controller guard runs first.
        outcome = ToolExecutor(worker).execute(OPEN_APP, APP, str(uuid4()), launch_guard=reject, input_stamp=99)
        assert outcome["status"] == "FAILED" and outcome["error"]["code"] == "AUTHORIZATION_EXPIRED"
        assert outcome["executed"] is False and calls == ["enumerate", "guard"]
    finally:
        worker.close()


def test_blocked_app_discovery_cannot_launch_after_caller_timeout(monkeypatch):
    now, launched, late = [5.0], [], []
    release, completed = Event(), Event()
    backend, *_ = fixture_backend()

    def open_app(app_id, *, before_launch):
        assert release.wait(2)
        before_launch()
        launched.append(app_id)
        return APP_WINDOW

    def timed_out():
        now[0] += 4.0

    def report(result):
        late.append(result)
        completed.set()

    monkeypatch.setattr(tool_executor, "monotonic", lambda: now[0])
    monkeypatch.setattr(desktop_apps, "open_app", open_app)
    worker = DesktopWorker(lambda: nullcontext(backend))
    executor, request_id = ToolExecutor(worker), str(uuid4())
    try:
        result = executor.execute(OPEN_APP, APP, request_id, launch_guard=lambda: None,
                                  input_stamp=100, on_submitted=timed_out)
        assert result["status"] == "UNKNOWN" and result["work_may_continue"] and executor.is_active(request_id)
        assert executor.on_late_result(request_id, report)
        release.set()
        assert completed.wait(2) and not launched
        assert late[0]["status"] == "FAILED" and late[0]["error"]["code"] == "APP_LAUNCH_EXPIRED"
        assert late[0]["executed"] is False and not late[0]["work_may_continue"]
    finally:
        release.set()
        worker.close()


@pytest.mark.parametrize("baseline", [None, {**APP_WINDOW, "app_id": "calculator"}, {**APP_WINDOW, "pid": True}])
def test_app_recovery_cannot_certify_an_unrelated_window_without_execution_evidence(baseline):
    worker, released = FakeWorker(APP_WINDOW), []
    outcome = ToolExecutor(worker).verify(APP_STEP, str(uuid4()), baseline=baseline, on_submitted=lambda: released.append(True))
    assert outcome["status"] == "UNKNOWN" and outcome["error"]["code"] == "APP_WINDOW_UNCONFIRMED"
    assert not worker.calls and released == [True]


def test_app_execution_rejects_unrelated_outputs_and_verification_overrides():
    worker = FakeWorker({**APP_WINDOW, "app_id": "notepad"})
    executor = ToolExecutor(worker)
    result = executor.execute(OPEN_APP, APP, str(uuid4()), launch_guard=lambda: None)
    assert result["status"] == "UNKNOWN" and result["error"]["code"] == "INVALID_TOOL_RESPONSE"
    with pytest.raises(AgentError) as rejected:
        executor.verify({**APP_STEP, "verification": {"property": "app_window", "app_id": "notepad"}},
                        str(uuid4()), baseline=APP_WINDOW)
    assert rejected.value.code == "UNSUPPORTED_VERIFICATION" and len(worker.calls) == 1


@pytest.mark.parametrize("key", ["hwnd", "pid"])
def test_late_app_readback_requires_the_same_window_even_if_caller_changes_baseline(key):
    class Delayed(Future):
        def result(self, timeout=None):
            if timeout is not None:
                assert timeout == 4
                raise TimeoutError
            return super().result()

    class ReadOnlyWorker:
        def submit(self, request_id, operation, arguments):
            assert operation == "verify-app" and arguments == APP
            return future

    future, baseline, request_id = Delayed(), APP_WINDOW.copy(), str(uuid4())
    executor = ToolExecutor(ReadOnlyWorker())
    result = executor.verify(APP_STEP, request_id, baseline=baseline)
    assert result["status"] == "UNKNOWN" and result["work_may_continue"] and executor.is_active(request_id)
    late = []
    assert executor.on_late_result(request_id, late.append)
    baseline[key] = 77
    future.set_result(baseline)
    assert late[0]["status"] == "UNKNOWN" and late[0]["error"]["code"] == "APP_WINDOW_CHANGED"
    assert late[0]["evidence"] is None and not executor.is_active(request_id)
