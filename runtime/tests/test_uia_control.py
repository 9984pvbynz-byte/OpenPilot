"""Deterministic native-provider unit tests; these are not Windows acceptance evidence."""

from contextlib import nullcontext
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import INVOKE, SET_VALUE
from openpilot_runtime.desktop_activity import DesktopActivity, InputSample
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.text_comparison import MAX_TEXT
from openpilot_runtime.windows_uia import DesktopError, WindowsUIA, _PATTERNS, _TreeReader, _Win32Windows


class NativeError(Exception):
    def __init__(self, hresult):
        super().__init__("private provider detail")
        self.hresult = hresult


class Pattern:
    def __init__(self, element):
        self.element = element
        self.calls = 0
        self.read_only = False
        self.after_call = None
        self.call_error = None
        self.read_error = False
        self.toggle_state = 0
        self.expand_state = 0

    def QueryInterface(self, interface):
        return self

    @property
    def CurrentIsReadOnly(self):
        return self.read_only

    @property
    def CurrentValue(self):
        if self.read_error:
            raise NativeError(0x80040201)
        return self.element.value

    @property
    def CurrentToggleState(self):
        return self.toggle_state

    @property
    def CurrentExpandCollapseState(self):
        return self.expand_state

    def Invoke(self):
        self.calls += 1
        if self.after_call:
            self.after_call()
        if self.call_error:
            raise self.call_error

    def SetValue(self, value):
        self.element.value = value
        self.Invoke()


class Element:
    def __init__(self, number, *, parent=None, kind=1):
        self.number, self.parent = number, parent
        self.children = []
        if parent:
            parent.children.append(self)
        self.CurrentProcessId = 20
        self.CurrentNativeWindowHandle = 9 if parent is None else 0
        self.CurrentIsPassword = False
        self.CurrentIsEnabled = True
        self.CurrentName = f"Control {number}"
        self.ControlType, self.AutomationId, self.ClassName = kind, str(number), "Fixture"
        self.BoundingRectangle = SimpleNamespace(left=0, top=0, right=100, bottom=30)
        self.value = ""
        self.patterns = {}
        self.query_errors = {}
        self.stale_id = False
        self.stale_metadata = False

    @property
    def Name(self):
        return self.CurrentName

    def GetRuntimeId(self):
        if self.stale_id:
            raise NativeError(0x80040201)
        return (42, self.number)

    def GetCurrentPattern(self, pattern_id):
        if pattern_id in self.query_errors:
            raise self.query_errors[pattern_id]
        return self.patterns.get(pattern_id)

    def add_pattern(self, name):
        pattern = Pattern(self)
        self.patterns[_PATTERNS[name][0]] = pattern
        return pattern


class Walker:
    def GetFirstChildElement(self, element):
        return next(iter(element.children), None)

    def GetNextSiblingElement(self, element):
        siblings = element.parent.children
        index = siblings.index(element) + 1
        return siblings[index] if index < len(siblings) else None

    def GetParentElement(self, element):
        return element.parent


def fixture_backend():
    root = Element(0)
    editor, button, observer, other = [Element(i, parent=root) for i in range(1, 5)]
    value_pattern = editor.add_pattern("ValuePattern")
    invoke_pattern = button.add_pattern("InvokePattern")
    window = {"title": "Fixture", "hwnd": 9, "pid": 20, "bounds": {"left": 0, "top": 0, "right": 100, "bottom": 100, "width": 100, "height": 100}}
    backend = WindowsUIA()
    backend._focus_guarded = True
    backend._activity = DesktopActivity(sample=lambda: InputSample(100, 900))
    backend._windows = SimpleNamespace(require_default_desktop=lambda: None, describe=lambda hwnd: window if hwnd == 9 else None)
    backend._automation = SimpleNamespace(ElementFromHandle=lambda hwnd: root, CompareElements=lambda a, b: a is b)
    backend._walker = Walker()

    def wrap(*, element):
        if element.stale_metadata:
            raise NativeError(0x80040201)
        return element

    backend._uia = SimpleNamespace(Control=wrap, ControlTypeNames={1: "EditControl"})
    backend._core = SimpleNamespace(**{interface: object() for _, interface in _PATTERNS.values()})
    return backend, root, editor, button, observer, other, value_pattern, invoke_pattern


TARGET = {"hwnd": 9, "pid": 20}


def ref(element):
    return {"runtime_id": [42, element.number]}


@pytest.mark.parametrize("tool", [INVOKE, SET_VALUE])
@pytest.mark.parametrize(("guarded", "stamp", "sample", "code"), [
    (False, 100, InputSample(100, 900), "UIA_FOCUS_UNAVAILABLE"),
    (True, 100, InputSample(101, 900), "DESKTOP_INPUT_CHANGED"),
    (True, 100, InputSample(100, 10), "DESKTOP_INPUT_CHANGED"),
    (True, 100, None, "DESKTOP_INPUT_UNAVAILABLE"),
    (True, None, InputSample(100, 900), "DESKTOP_INPUT_UNAVAILABLE"),
])
def test_worker_rechecks_before_native_effect(tool, guarded, stamp, sample, code):
    backend, _, editor, button, _, _, value, invoke = fixture_backend()
    backend._focus_guarded = guarded
    backend._activity = DesktopActivity(sample=lambda: sample)
    if not guarded:
        for control in (editor, button):
            state = backend.capabilities(TARGET, ref(control))
            assert state["allowed_operations"] == [] and state["pattern_errors"][0]["code"] == code
        assert backend.capabilities(TARGET, ref(editor))["current_value"] == ""
    before = {"control": ref(editor), "property": "value", "expected": ""}
    inputs = {"target": TARGET, "control": ref(editor), "value": "after"} if tool == SET_VALUE else {
        "target": TARGET, "control": ref(button), "verification": {**before, "expected": "after"},
    }
    worker = DesktopWorker(lambda: nullcontext(backend))
    try:
        result = ToolExecutor(worker).execute(tool, inputs, str(uuid4()), precondition=before, input_stamp=stamp)
    finally:
        worker.close()
    assert result["status"] == "FAILED" and result["error"]["code"] == code
    assert result["executed"] is False and result["work_may_continue"] is False
    assert value.calls == invoke.calls == 0 and editor.value == ""


def test_capabilities_report_native_support_not_control_type_or_name():
    backend, _, editor, button, _, other, value, _ = fixture_backend()
    editor.CurrentName = "Button that looks invokable"
    for element, supported in ((editor, "ValuePattern"), (button, "InvokePattern")):
        result = backend.capabilities(TARGET, ref(element))
        assert result["exists"] is True
        assert result["control"]["runtime_id"] == ref(element)["runtime_id"]
        assert result["control"]["children"] == []
        assert result["patterns"] == {name: name == supported for name in _PATTERNS}
        assert result["pattern_errors"] == []
    assert backend.capabilities(TARGET, ref(other))["allowed_operations"] == []
    value.read_only = True
    assert backend.capabilities(TARGET, ref(editor))["allowed_operations"] == []


def test_all_six_patterns_are_queried_and_errors_are_not_misreported_as_unsupported():
    backend, _, editor, *_ = fixture_backend()
    for name in _PATTERNS:
        editor.add_pattern(name)
    assert all(backend.capabilities(TARGET, ref(editor))["patterns"].values())
    editor.query_errors[_PATTERNS["InvokePattern"][0]] = NativeError(0x80040201)
    editor.query_errors[_PATTERNS["TextPattern"][0]] = NativeError(0x80040204)
    result = backend.capabilities(TARGET, ref(editor))
    assert result["patterns"]["InvokePattern"] is None
    assert result["patterns"]["TextPattern"] is False
    assert result["pattern_errors"] == [{"pattern": "InvokePattern", "code": "PATTERN_QUERY_FAILED"}]
    assert "invoke" not in result["allowed_operations"]


def test_capabilities_limit_value_and_never_read_password_control_value():
    backend, _, editor, _, _, _, value, _ = fixture_backend()
    editor.value = "字" * 1025
    result = backend.capabilities(TARGET, ref(editor))
    assert result["current_value"] == "字" * 1024 and result["value_truncated"] is True
    editor.CurrentIsPassword, value.read_error = True, True
    result = backend.capabilities(TARGET, ref(editor))
    assert result["is_password"] is True and result["current_value"] is None
    assert result["allowed_operations"] == [] and result["pattern_errors"] == []


def test_failed_value_read_is_explicit_and_does_not_claim_no_value_pattern():
    backend, _, editor, _, _, _, value, _ = fixture_backend()
    value.read_error = True
    result = backend.capabilities(TARGET, ref(editor))
    assert result["patterns"]["ValuePattern"] is True and result["current_value"] is None
    assert result["pattern_errors"] == [{"pattern": "ValuePattern", "code": "VALUE_READ_FAILED"}]


@pytest.fixture
def comparison_windows():
    backend, first_root, first, *_ = fixture_backend()
    second_root = Element(5)
    second_root.CurrentNativeWindowHandle = 10
    second = Element(6, parent=second_root)
    second.add_pattern("ValuePattern")
    windows = {hwnd: {"hwnd": hwnd, "pid": 20, "title": title} for hwnd, title in ((9, "A"), (10, "B"))}
    backend._windows.describe = windows.get
    backend._automation.ElementFromHandle = {9: first_root, 10: second_root}.get
    sources = [{"target": {"hwnd": hwnd, "pid": 20}, "title": windows[hwnd]["title"], "control": ref(element)}
               for hwnd, element in ((9, first), (10, second))]
    return backend, sources, first, second


def document(element, text):
    # Like RichEdit, count UTF-16 units and omit a partially requested surrogate pair.
    def get_text(limit):
        assert limit > 0
        return text.encode("utf-16-le")[:limit * 2].decode("utf-16-le", errors="ignore")

    element.add_pattern("TextPattern").DocumentRange = SimpleNamespace(GetText=get_text)


def test_compare_prefers_full_text_range_over_value_with_extra_carriage_return(comparison_windows):
    backend, sources, first, second = comparison_windows
    prefix = "龙门验收文本" * 1024 + "交付时间：十二月1"
    for element, day in ((first, "5"), (second, "6")):
        text = prefix + day + "日。"
        element.value = text + "\r"
        document(element, text)
    result = backend.compare_values(*sources)
    assert result["single_change"] and result["first_difference"] == len(prefix) + 1
    assert result["left"]["quote"].endswith("交付时间：十二月15日。")
    assert result["right"]["quote"].endswith("交付时间：十二月16日。")


def test_compare_value_only_reads_more_than_display_preview(comparison_windows):
    backend, sources, first, second = comparison_windows
    first.value = "😀" * 2046 + "甲"
    second.value = "😀" * 2046 + "乙"
    assert backend.compare_values(*sources)["first_difference"] == 2047


@pytest.mark.parametrize("text", [
    pytest.param("😀" * 2047 + "文", id="4095-utf16-units"),
    pytest.param("😀" * 2048, id="4096-utf16-units"),
    pytest.param("😀文" * 1365 + "\ud83d", id="split-surrogate"),
    pytest.param("正文\ud83d", id="unpaired-surrogate-in-short-value"),
    pytest.param("前\0后", id="embedded-nul"),
])
def test_compare_rejects_potentially_truncated_value_instead_of_reporting_equal(comparison_windows, text):
    backend, sources, first, second = comparison_windows
    first.value = second.value = text
    with pytest.raises(DesktopError) as failure:
        backend.compare_values(*sources)
    assert failure.value.code == "COMPARISON_UNAVAILABLE"


def test_compare_text_range_checks_one_whole_extra_character_at_utf16_boundary(comparison_windows):
    backend, sources, first, second = comparison_windows
    text = "😀" * MAX_TEXT
    document(first, text)
    document(second, text)
    assert backend.compare_values(*sources)["left"]["length"] == MAX_TEXT
    document(second, text + "😄")
    with pytest.raises(DesktopError) as failure:
        backend.compare_values(*sources)
    assert failure.value.code == "COMPARISON_TOO_LONG"


@pytest.mark.parametrize(("scenario", "code"), [
    ("password", "PASSWORD_CONTROL"),
    ("renamed", "COMPARISON_TARGET_CHANGED"),
])
def test_compare_checks_source_before_reading_patterns(comparison_windows, scenario, code):
    backend, sources, _, second = comparison_windows
    if scenario == "password":
        second.CurrentIsPassword = True
    else:
        backend._windows.describe(10)["title"] = "another document"
    second.GetCurrentPattern = lambda _: pytest.fail("A protected or replaced source must not be read")
    with pytest.raises(DesktopError) as failure:
        backend.compare_values(*sources)
    assert failure.value.code == code


def test_read_and_quote_on_worker_bind_every_source_even_outside_tail(comparison_windows):
    backend, sources, first, second = comparison_windows
    text = "😀" * 6000 + "原文：交付日为周五。"
    first.value = "甲" * 1200
    second.value = "incomplete preview"
    document(second, text)
    worker = DesktopWorker(lambda: nullcontext(backend))

    def submit(operation, **kwargs):
        return worker.submit(str(uuid4()), operation, kwargs).result(timeout=2)

    try:
        a, b = [submit("read-text", source=source, start=0, digest=None) for source in sources]
        assert b == {"length": len(text), "start": len(text) - 1023, "text": text[-1024:],
                     "digest": sha256(text.encode("utf-8")).hexdigest()}
        assert submit("read-text", source=sources[1], start=6001, digest=b["digest"])["text"] == text[6000:]
        bindings = [{"source": sources[0], "digest": a["digest"]}, {"source": sources[1], "digest": b["digest"]}]
        request = {"sources": bindings, "source_index": 1, "quote_start": 6004, "quote": "交付日为周五。"}
        assert submit("quote-text", **request) == {
            "title": "B", "length": len(text), "quote_start": 6004, "quote": "交付日为周五。",
        }
        first.value = "乙" + first.value[1:]  # Uncited source; unchanged tail, different full text.
        assert submit("read-text", source=sources[0], start=0, digest=a["digest"]).code == "TEXT_CHANGED"
        assert submit("quote-text", **request).code == "TEXT_CHANGED"
    finally:
        worker.close()


def test_read_empty_and_boundaries(comparison_windows):
    backend, sources, first, _ = comparison_windows
    for start in (0, 1):
        assert backend.read_text(sources[0], start, None) == {
            "start": 1, "text": "", "length": 0, "digest": sha256(b"").hexdigest(),
        }
    document(first, "😀" * MAX_TEXT)
    assert backend.read_text(sources[0], MAX_TEXT, None)["text"] == "😀"
    for start in (-1, MAX_TEXT + 1):
        with pytest.raises(DesktopError) as failure:
            backend.read_text(sources[0], start, None)
        assert failure.value.code == "TEXT_RANGE_INVALID"


@pytest.mark.parametrize(("scenario", "code"), [
    ("password", "PASSWORD_CONTROL"), ("renamed", "COMPARISON_TARGET_CHANGED"),
    ("truncated", "COMPARISON_UNAVAILABLE"), ("oversize", "COMPARISON_TOO_LONG"),
])
def test_read_and_quote_fail_closed_when_provider_becomes_unsafe(comparison_windows, scenario, code):
    backend, sources, first, _ = comparison_windows
    source = sources[0]
    first.value = "原文"
    reading = backend.read_text(source, 1, None)
    if scenario == "password":
        first.CurrentIsPassword = True
    elif scenario == "renamed":
        backend._windows.describe(9)["title"] = "Replaced"
    elif scenario == "truncated":
        first.value = "😀" * 2047 + "文"
    else:
        document(first, "😀" * (MAX_TEXT + 1))
    with pytest.raises(DesktopError) as read_failure:
        backend.read_text(source, 1, reading["digest"])
    with pytest.raises(DesktopError) as quote_failure:
        backend.quote_text([{"source": source, "digest": reading["digest"]}], 0, 1, "原文")
    assert read_failure.value.code == quote_failure.value.code == code


@pytest.mark.parametrize(("position", "quote", "code"), [
    (0, "交付", "TEXT_RANGE_INVALID"), (5, "交付", "TEXT_RANGE_INVALID"),
    (2, "交付", "TEXT_QUOTE_INVALID"), (3, "交货", "TEXT_QUOTE_INVALID"),
])
def test_quote_checks_exact_position_and_content(comparison_windows, position, quote, code):
    backend, sources, first, _ = comparison_windows
    first.value = "😀：交付"
    reading = backend.read_text(sources[0], 0, None)
    with pytest.raises(DesktopError) as failure:
        backend.quote_text([{"source": sources[0], "digest": reading["digest"]}], 0, position, quote)
    assert failure.value.code == code


def test_set_value_uses_fresh_read_and_only_matching_actual_value_is_verified():
    backend, _, editor, _, _, _, value, _ = fixture_backend()
    result = backend.set_value(TARGET, ref(editor), "OpenPilot 验证成功", input_stamp=100)
    assert result["verification_status"] == "VERIFIED"
    assert result["action_performed"] is True and result["work_may_continue"] is False
    assert result["observed"] == {"property": "value", "value": "OpenPilot 验证成功"}
    value.after_call = lambda: setattr(editor, "value", "provider changed the text")
    result = backend.set_value(TARGET, ref(editor), "expected", input_stamp=100)
    assert result["verification_status"] == "FAILED" and result["action_performed"] is True
    assert result["observed"]["value"] == editor.value


def test_read_failure_after_set_value_is_unknown_without_retry():
    backend, _, editor, _, _, _, value, _ = fixture_backend()
    value.after_call = lambda: setattr(value, "read_error", True)
    result = backend.set_value(TARGET, ref(editor), "written once", input_stamp=100)
    assert result["verification_status"] == "UNKNOWN" and result["action_performed"] is True
    assert editor.value == "written once" and value.calls == 1
    assert result["observed"] is None


def test_set_value_re_resolves_the_control_after_native_action():
    backend, root, editor, _, _, _, value, _ = fixture_backend()
    value.after_call = lambda: root.children.remove(editor)
    result = backend.set_value(TARGET, ref(editor), "once", input_stamp=100)
    assert result["verification_status"] == "UNKNOWN" and value.calls == 1


@pytest.mark.parametrize(("actual", "read_error", "failure"), [
    ("a" * 1024, False, None),
    ("a" * 1024 + "new", False, "PRECONDITION_CHANGED"),
    ("private intervening edit", False, "PRECONDITION_CHANGED"),
    (None, False, "PRECONDITION_UNAVAILABLE"),
    ("a" * 1024, True, "PRECONDITION_UNAVAILABLE"),
])
def test_guarded_set_value_rechecks_raw_untruncated_text_on_worker(actual, read_error, failure):
    backend, _, editor, _, _, _, pattern, _ = fixture_backend()
    editor.value = "a" * 1024
    old = backend.capabilities(TARGET, ref(editor))["current_value"]
    baseline = {"control": ref(editor), "property": "value", "expected": old}
    editor.value, pattern.read_error = actual, read_error
    worker = DesktopWorker(lambda: nullcontext(backend))
    try:
        result = ToolExecutor(worker).execute(SET_VALUE, {"target": TARGET, "control": ref(editor), "value": "after"},
                                              str(uuid4()), precondition=baseline, input_stamp=100)
    finally:
        worker.close()
    if failure:
        assert result["error"]["code"] == failure and result["status"] == "FAILED"
        assert result["executed"] is False and result["work_may_continue"] is False
        assert pattern.calls == 0 and editor.value == actual
        assert "private intervening edit" not in str(result) and old not in str(result)
    else:
        assert result["status"] == "SUCCEEDED" and pattern.calls == 1 and editor.value == "after"


@pytest.mark.parametrize(("prop", "original", "actual", "expected", "failure"), [
    ("value", "old", "old", "new", None),
    ("value", "old", "new", "new", "PRECONDITION_CHANGED"),
    ("value", "old", "unrelated", "new", "PRECONDITION_CHANGED"),
    ("value", "old", None, "new", "PRECONDITION_UNAVAILABLE"),
    ("is_enabled", False, False, True, None),
    ("is_enabled", False, True, True, "PRECONDITION_CHANGED"),
    ("is_enabled", False, None, True, "PRECONDITION_UNAVAILABLE"),
])
def test_guarded_invoke_rechecks_observer_before_call(prop, original, actual, expected, failure):
    backend, _, editor, button, _, _, _, invoke = fixture_backend()
    attr = "value" if prop == "value" else "CurrentIsEnabled"
    setattr(editor, attr, actual)
    invoke.after_call = lambda: setattr(editor, attr, expected)
    condition = {"control": ref(editor), "property": prop, "expected": expected}
    worker = DesktopWorker(lambda: nullcontext(backend))
    try:
        result = ToolExecutor(worker).execute(INVOKE, {"target": TARGET, "control": ref(button), "verification": condition},
                                              str(uuid4()), precondition={**condition, "expected": original}, input_stamp=100)
    finally:
        worker.close()
    if failure:
        assert result["error"]["code"] == failure and result["status"] == "FAILED"
        assert result["executed"] is False and result["work_may_continue"] is False and invoke.calls == 0
    else:
        assert result["status"] == "SUCCEEDED" and invoke.calls == 1


def test_invoke_is_verified_only_by_explicit_fresh_observer_state():
    backend, _, _, button, observer, _, _, invoke = fixture_backend()
    invoke.after_call = lambda: setattr(observer, "CurrentName", "Invoked:1")
    condition = {"control": ref(observer), "property": "name", "expected": "Invoked:1"}
    result = backend.invoke(TARGET, ref(button), condition, input_stamp=100)
    assert result["verification_status"] == "VERIFIED"
    assert result["observed"] == {"property": "name", "value": "Invoked:1"}
    result = backend.invoke(TARGET, ref(button), {**condition, "expected": "different"}, input_stamp=100)
    assert result["verification_status"] == "FAILED"
    result = backend.invoke(TARGET, ref(button), input_stamp=100)
    assert result["verification_status"] == "UNKNOWN" and result["action_performed"] is True
    assert invoke.calls == 3


@pytest.mark.parametrize(("property_name", "pattern_name", "attribute", "expected"), [
    ("toggle_state", "TogglePattern", "toggle_state", "On"),
    ("expand_collapse_state", "ExpandCollapsePattern", "expand_state", "Expanded"),
])
def test_invoke_can_verify_actual_toggle_and_expand_state(property_name, pattern_name, attribute, expected):
    backend, _, _, button, observer, _, _, invoke = fixture_backend()
    pattern = observer.add_pattern(pattern_name)
    invoke.after_call = lambda: setattr(pattern, attribute, 1)
    result = backend.invoke(TARGET, ref(button), {"control": ref(observer), "property": property_name, "expected": expected}, input_stamp=100)
    assert result["verification_status"] == "VERIFIED" and result["observed"]["value"] == expected


def test_invoke_observer_unavailable_after_action_is_unknown_and_never_replayed():
    backend, root, _, button, observer, _, _, invoke = fixture_backend()
    invoke.after_call = lambda: root.children.remove(observer)
    result = backend.invoke(TARGET, ref(button), {"control": ref(observer), "property": "name", "expected": "done"}, input_stamp=100)
    assert result["verification_status"] == "UNKNOWN" and invoke.calls == 1


def test_invoke_noop_cannot_verify_a_state_that_was_already_satisfied():
    backend, _, _, button, observer, _, _, invoke = fixture_backend()
    result = backend.invoke(TARGET, ref(button), {"control": ref(observer), "property": "is_enabled", "expected": True}, input_stamp=100)
    assert result["verification_status"] == "UNKNOWN" and result["action_performed"] is True
    assert result["diagnostics"][0]["code"] == "VERIFICATION_ALREADY_SATISFIED"
    assert invoke.calls == 1


@pytest.mark.parametrize(("error", "expected", "performed"), [
    (NativeError(0x80040200), "FAILED", False),
    (NativeError(0x80070005), "FAILED", False),
    (NativeError(0x80040201), "UNKNOWN", None),
    (OSError("provider returned after writing"), "UNKNOWN", None),
])
def test_native_action_exceptions_keep_ambiguous_outcomes_unknown(error, expected, performed):
    backend, _, editor, _, _, _, value, _ = fixture_backend()
    value.call_error = error
    result = backend.set_value(TARGET, ref(editor), "possibly written", input_stamp=100)
    assert result["verification_status"] == expected and result["action_performed"] is performed
    assert value.calls == 1
    assert "private provider detail" not in str(result)
    assert result["work_may_continue"] is (expected == "UNKNOWN")


@pytest.mark.parametrize(("scenario", "code"), [
    ("readonly", "CONTROL_READ_ONLY"), ("password", "PASSWORD_CONTROL"),
    ("disabled", "CONTROL_DISABLED"), ("unsupported", "PATTERN_UNSUPPORTED"),
    ("stale", "CONTROL_NOT_FOUND"), ("wrong_pid", "WINDOW_NOT_FOUND"),
    ("wrong_hwnd", "WINDOW_NOT_FOUND"), ("cross_process", "CONTROL_TARGET_MISMATCH"),
    ("unsafe_desktop", "DESKTOP_NOT_ALLOWED"),
])
def test_preflight_failures_do_not_call_native_action(scenario, code):
    backend, root, editor, _, _, _, value, _ = fixture_backend()
    target = dict(TARGET)
    if scenario == "readonly":
        value.read_only = True
    elif scenario == "password":
        editor.CurrentIsPassword = True
    elif scenario == "disabled":
        editor.CurrentIsEnabled = False
    elif scenario == "unsupported":
        editor.patterns.clear()
    elif scenario == "stale":
        root.children.remove(editor)
    elif scenario == "wrong_pid":
        target["pid"] = 21
    elif scenario == "wrong_hwnd":
        target["hwnd"] = 10
    elif scenario == "cross_process":
        editor.CurrentProcessId = 21
    elif scenario == "unsafe_desktop":
        def reject():
            raise DesktopError("DESKTOP_NOT_ALLOWED", 403, "No access to the input desktop.")
        backend._windows.require_default_desktop = reject
    with pytest.raises(DesktopError) as failure:
        backend.set_value(target, ref(editor), "must not be written", input_stamp=100)
    assert failure.value.code == code and value.calls == 0


def test_stale_capability_control_and_pattern_failure_are_explicit_errors():
    backend, _, editor, *_ = fixture_backend()
    editor.stale_id = True
    with pytest.raises(DesktopError, match="reliably located") as unavailable:
        backend.capabilities(TARGET, ref(editor))
    assert unavailable.value.code == "CONTROL_UNAVAILABLE"


def test_inspection_preserves_metadata_when_a_runtime_id_cannot_be_read():
    backend, root, editor, *_ = fixture_backend()
    editor.stale_id = True
    result = _TreeReader(backend._uia, backend._walker, 1, 10).read(root)
    node = result["root"]["children"][0]
    assert node["name"] == editor.Name and node["runtime_id"] is None


@pytest.mark.parametrize("desktop_name", ["Default", "Winlogon", "OtherDesktop"])
def test_input_desktop_guard_never_switches_desktops_and_closes_its_handle(desktop_name):
    windows = _Win32Windows.__new__(_Win32Windows)
    closed = []
    windows._open_input_desktop = lambda flags, inherit, access: 7

    def information(handle, index, output, size, required):
        output.value = desktop_name
        return True

    windows._desktop_information = information
    windows._close_desktop = closed.append
    if desktop_name == "Default":
        windows.require_default_desktop()
    else:
        with pytest.raises(DesktopError) as denied:
            windows.require_default_desktop()
        assert denied.value.code == "DESKTOP_NOT_ALLOWED"
    assert closed == [7]


def test_input_desktop_guard_refuses_unreadable_secure_desktop():
    windows = _Win32Windows.__new__(_Win32Windows)
    windows._open_input_desktop = lambda *args: 0
    with pytest.raises(DesktopError) as denied:
        windows.require_default_desktop()
    assert denied.value.code == "DESKTOP_NOT_ALLOWED"
