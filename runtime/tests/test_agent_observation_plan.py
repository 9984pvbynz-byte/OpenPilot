"""Local observation plans through the real task controller, isolated desktop and model."""

import json
from threading import Event

import pytest

from openpilot_runtime.agent.tools import CAPABILITIES, COMPARE, INSPECT, LIST, QUOTE_TEXT, READ_TEXT, SET_VALUE
from openpilot_runtime.model_provider import GenerationResult
from openpilot_runtime.text_comparison import compare_texts
from test_agent_loop import start, uid, wait_for
from test_agent_planner import configured, reply
from test_agent_reading import LINES, PREFIX, reading
from test_agent_sequence import sequence, wait_for_settlement

TITLES = ["分拣单（1）", "分拣单（2）"]
READ_GOAL = "阅读分拣单（1）和分拣单（2）的末尾，引用原文回答东区的分拣码。"
WRITE_GOAL = "在 Fixture 把城市替换成成都"


def plan(kind, titles=TITLES, *, control=None, start=None):
    return reply(LIST, title=titles[0] if len(titles) == 1 else "分拣单", observation_plan={
        "kind": kind, "titles": titles, "control": control, "start": start,
    })


def tools(detail):
    return [step["tool_id"] for step in detail["steps"]]


def hold_first_call(desktop, method):
    entered, release = Event(), Event()
    original = getattr(desktop, method)

    def hold(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(*args, **kwargs)

    setattr(desktop, method, hold)
    return entered, release


def test_compare_preserves_requested_order_and_independently_verifies_with_one_call(reading):
    ctl, desktop, adapter = reading
    reads = []

    def compare(left, right):
        a, b = left["target"]["hwnd"], right["target"]["hwnd"]
        reads.append((a, b))
        return compare_texts(left["title"], desktop.bodies[a - 80], right["title"], desktop.bodies[b - 80])

    desktop.compare_values = compare
    adapter.generate.side_effect = [plan("compare", TITLES[::-1])]
    tid = start(ctl, "依次比较分拣单（2）与分拣单（1）的正文，找出首处不同。")
    detail = wait_for(ctl, tid, "COMPLETED")
    assert tools(detail) == [LIST, INSPECT, CAPABILITIES, INSPECT, CAPABILITIES, COMPARE]
    assert adapter.generate.call_count == 1 and reads == [(81, 80)] * 2
    assert len(detail["authorizations"]) == 6 and not desktop.calls
    assert all(a["risk_level"] == "LOW" and a["status"] == "CONSUMED" for a in detail["authorizations"])
    result = detail["task"]["result"]
    assert result["verification_status"] == "VERIFIED"
    assert result["evidence"]["observed"]["first_difference"] == len(PREFIX) + 1


@pytest.mark.parametrize("changed", [False, True])
def test_read_two_documents_then_quote_with_two_calls(reading, changed):
    ctl, desktop, adapter = reading
    if changed:
        desktop.change_on_read = 2  # The uncited source changes during independent verification.
    adapter.generate.side_effect = [plan("read", start=0), reply(QUOTE_TEXT, control="r2", quote=LINES[1], answer="E-36")]
    tid = start(ctl, READ_GOAL)
    detail = wait_for(ctl, tid, "UNKNOWN" if changed else "COMPLETED")
    assert tools(detail) == [LIST] + [INSPECT, CAPABILITIES, READ_TEXT] * 2 + [QUOTE_TEXT]
    assert adapter.generate.call_count == 2 and desktop.quote_reads == 2 and not desktop.calls
    prompt = adapter.generate.call_args.args[1].messages[-1].content
    assert [s["text"] for s in json.loads(prompt)["segments"]] == [body[-1024:] for body in desktop.bodies]
    assert all(key not in prompt for key in ("仅本地可见", '"hwnd"', '"pid"', '"runtime_id"', '"digest"'))
    task = detail["task"]
    if changed:
        assert task["error"]["code"] == "TEXT_CHANGED"
        assert not (task["result"] or {}).get("answer")
    else:
        assert task["result"]["answer"] == "E-36" and task["result"]["verification_status"] == "VERIFIED"


def test_read_can_request_more_from_the_same_source(reading):
    ctl, desktop, adapter = reading
    adapter.generate.side_effect = [
        plan("read", TITLES[:1], start=1), reply(READ_TEXT, control="s1", start=0),
        reply(QUOTE_TEXT, control="r2", quote=LINES[0], answer="W-27"),
    ]
    tid = start(ctl, "从头阅读分拣单（1），引用原文回答西区的分拣码。")
    detail = wait_for(ctl, tid, "COMPLETED")
    assert tools(detail) == [LIST, INSPECT, CAPABILITIES, READ_TEXT, READ_TEXT, QUOTE_TEXT]
    assert adapter.generate.call_count == 3 and desktop.quote_reads == 2
    assert detail["steps"][4]["input"]["digest"] == detail["executions"][3]["output"]["digest"]
    assert detail["task"]["result"]["evidence"]["observed"]["quote_start"] == len(PREFIX) + 1


def replace(value, **fields):
    return GenerationResult(text=json.dumps(dict(tool="replace", value=value, **fields)), finish_reason="stop")


def approve_located_write(sequence):
    ctl, form, adapter = sequence
    adapter.generate.side_effect = [plan("locate", ["Fixture"], control="城市"), replace("成都")]
    tid = start(ctl, WRITE_GOAL)
    grant = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"][-1]
    assert not form.writes and grant["risk_level"] == "HIGH" and grant["status"] == "PENDING"
    ctl.decide_authorization(uid(), tid, grant["authorization_id"], "grant")
    return tid


def test_locate_returns_to_model_then_requires_authorization_and_readback(sequence):
    ctl, form, adapter = sequence
    tid = approve_located_write(sequence)
    detail = wait_for(ctl, tid, "COMPLETED")
    assert tools(detail) == [LIST, INSPECT, CAPABILITIES, SET_VALUE] and adapter.generate.call_count == 2
    assert set(adapter.generate.call_args.args[1].output_schema["required"]) == {"tool", "value"}
    assert form.writes == [(0, "成都")] and (1, 0) in form.reads
    assert detail["task"]["result"]["verification_status"] == "VERIFIED"


@pytest.mark.parametrize("identity", ["title", "control_type"])
@pytest.mark.parametrize("after_write", [False, True])
def test_locate_rechecks_identity_at_write_and_independent_readback(sequence, identity, after_write):
    ctl, form, _ = sequence
    window, control, write = form.window, form.control, form.set_value

    def change_identity():
        # Keep HWND, PID, runtime ID, label, automation ID and current value intact.
        if identity == "title":
            form.window = lambda: {**window(), "title": "Other"}
        else:
            form.control = lambda runtime_id: {**control(runtime_id), "control_type": "DocumentControl"}

    def replace(*args, **kwargs):
        if not after_write:
            change_identity()
        result = write(*args, **kwargs)
        if after_write:
            change_identity()
        return result

    form.set_value = replace
    tid = approve_located_write(sequence)
    detail = wait_for(ctl, tid, "UNKNOWN" if after_write else "FAILED")
    if after_write:
        assert form.writes == [(0, "成都")] and (1, 0) in form.reads
        assert detail["task"]["result"]["verification_status"] == "UNKNOWN"
    else:
        assert not form.writes and detail["executions"][-1]["executed"] is False
        assert detail["task"]["error"]["code"] == "PRECONDITION_CHANGED"


def test_locate_recovery_cannot_credit_a_manual_edit_for_a_rejected_write(sequence):
    ctl, form, _ = sequence
    entered, release = hold_first_call(form, "set_value")
    try:
        tid = approve_located_write(sequence)
        assert entered.wait(5)
        assert ctl.pause_task(uid(), tid)["task"]["status"] == "UNKNOWN"
        form.values[0] = "正在编辑"
    finally:
        release.set()
    settled = wait_for_settlement(ctl, tid)
    assert settled["task"]["status"] == "UNKNOWN"
    assert settled["executions"][-1]["status"] == settled["steps"][-1]["status"] == "FAILED"
    assert settled["executions"][-1]["error"]["code"] == "PRECONDITION_CHANGED"
    form.values[0] = "成都"
    recovered = ctl.recover_task(uid(), tid)
    assert recovered["task"]["status"] == "FAILED" and not form.writes
    assert recovered["task"]["error"]["code"] == "PRECONDITION_CHANGED"


@pytest.mark.parametrize("case,last_tool", [
    ("duplicate_window", LIST), ("partial_windows", LIST), ("ambiguous_field", INSPECT),
    ("partial_tree", INSPECT), ("renamed", CAPABILITIES), ("other_field", CAPABILITIES),
    ("invented_value", CAPABILITIES), ("inject_ref", CAPABILITIES),
])
def test_locate_rejects_uncertain_identity_or_model_scope_changes(sequence, case, last_tool):
    ctl, form, adapter = sequence
    inspect, capabilities = form.inspect, form.capabilities

    def tree(*args, **kwargs):
        data = inspect(*args, **kwargs)
        if case == "ambiguous_field":
            data["root"]["children"][-1]["automation_id"] = "城市"
        return {**data, "truncated": case == "partial_tree"}

    def cap(*args, **kwargs):
        data = capabilities(*args, **kwargs)
        if case == "renamed":
            data["control"]["name"] = "其他"
        return data

    windows = [form.window()]
    if case == "duplicate_window":
        windows.append({**form.window(), "hwnd": 99})
    form.list_windows = lambda **kw: {"windows": windows, "truncated": case == "partial_windows"}
    form.inspect, form.capabilities = tree, cap
    # A model attempting to reacquire a different enabled field must stop before the probe.
    second = replace("重庆" if case == "invented_value" else "成都")
    if case == "inject_ref":
        second = replace("成都", control="c3")
    if case == "other_field":
        second = reply(CAPABILITIES, control="c3")
    adapter.generate.side_effect = [plan("locate", ["Fixture"], control="城市"), second,
                                    reply(SET_VALUE, control="c3", value="成都")]
    tid = ctl.create_task(uid(), WRITE_GOAL, mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "FAILED")
    assert adapter.generate.call_count == (2 if case in ("other_field", "invented_value", "inject_ref") else 1)
    assert not form.writes and all(a["risk_level"] == "LOW" for a in detail["authorizations"])
    assert tools(detail)[-1] == last_tool
    assert (0, 1) not in form.reads


def test_read_plan_cannot_be_upgraded_to_write_even_with_full_access(reading):
    ctl, desktop, adapter = reading
    desktop.bodies[0] = LINES[0]  # A complete value: truncation alone would also reject the write.
    adapter.generate.side_effect = [plan("read", TITLES[:1], start=0), reply(SET_VALUE, control="c1", value="成都")]
    tid = ctl.create_task(uid(), "阅读分拣单（1），是否含有成都？", mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "FAILED")
    assert tools(detail) == [LIST, INSPECT, CAPABILITIES, READ_TEXT]
    assert adapter.generate.call_count == 2 and not desktop.calls
    assert all(a["risk_level"] == "LOW" for a in detail["authorizations"])


@pytest.mark.parametrize("changed", [False, True])
def test_pause_while_reading_discards_stale_observations_before_resume(reading, changed):
    ctl, desktop, adapter = reading
    entered, release = hold_first_call(desktop, "read_text")
    adapter.generate.side_effect = [plan("read", start=0), reply(QUOTE_TEXT, control="r2", quote=LINES[1], answer="E-36")]
    tid = start(ctl, READ_GOAL)
    try:
        assert entered.wait(5)
        ctl.pause_task(uid(), tid)
    finally:
        release.set()
    paused = wait_for_settlement(ctl, tid)  # PAUSED may precede completion of the in-flight read.
    assert paused["task"]["status"] == "PAUSED"
    assert tools(paused) == [LIST, INSPECT, CAPABILITIES, READ_TEXT] and adapter.generate.call_count == 1
    if changed:
        desktop.bodies[0] = "改" + desktop.bodies[0][1:]  # Same length and tail, different digest.
    ctl.resume_task(uid(), tid)
    detail = wait_for(ctl, tid, "FAILED" if changed else "COMPLETED")
    if changed:
        assert tools(detail)[4:] == [LIST, INSPECT, CAPABILITIES, READ_TEXT]
        assert adapter.generate.call_count == 1 and not desktop.quote_reads and not desktop.calls
        return
    assert tools(detail)[4:] == [LIST] + [INSPECT, CAPABILITIES, READ_TEXT] * 2 + [QUOTE_TEXT]
    assert adapter.generate.call_count == 2 and desktop.quote_reads == 2 and not desktop.calls
