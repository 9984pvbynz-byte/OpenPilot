"""Multi-field tasks through the real planner, controller and workers on a synthetic form."""

from contextlib import contextmanager, nullcontext
import json
from threading import Event
import time

import pytest

from fixtures.agent_runtime import Desktop
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.planner import SET_VALUE_AND_CONTINUE
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import CAPABILITIES, INSPECT, LIST, SET_VALUE
from openpilot_runtime.desktop_worker import DesktopWorker
from test_agent_loop import uid, wait_for
from test_agent_planner import configured, reply, selection

NAMES = ["城市", "区域", "备注"]
VALUES = ["成都", "青羊区", "  🚚 到货后通知"]


class Form(Desktop):
    def __init__(self):
        super().__init__()
        self.values = [f"原值{i}" for i in range(len(NAMES))]
        self.writes = []
        self.reads = []
        self.refreshed = Event()
        self.invalidate_first_after = None

    def list_windows(self, title, max_windows):
        if self.writes:
            self.refreshed.set()
        return super().list_windows(title, max_windows)

    def control(self, runtime_id):
        i = runtime_id[-1]
        return {**super().control(runtime_id), "name": NAMES[i], "automation_id": f"field{i}"}

    def inspect(self, target, **kwargs):
        # Reorder the fields after each write. The same model ref can now refer to a different field.
        fields = [self.control([42, i]) for i in range(len(NAMES))]
        fields = fields[self.calls:] + fields[:self.calls]
        root = {**super().control([10]), "control_type": "WindowControl", "children": fields}
        return {**super().inspect(target, **kwargs), "root": root, "node_count": len(fields) + 1}

    def capabilities(self, target, control):
        i = control["runtime_id"][-1]
        self.reads.append((self.calls, i))
        return {**super().capabilities(target, control), "current_value": self.values[i]}

    def set_value(self, target, control, value, *, precondition=None):
        i = control["runtime_id"][-1]
        self.value = self.values[i]
        result = super().set_value(target, control, value, precondition=precondition)
        self.writes.append((i, value))
        self.values[i] = self.value
        if self.calls == self.invalidate_first_after:
            self.values[0] = "联动改写"
        return result


def decide(channel, request, credential):
    observation = json.loads(request.messages[-1].content)
    memory = observation["working_memory"]
    if memory["mode"] == "unplanned":
        fields = [part.split("=", 1) for part in observation["goal"].split("；")]
        return reply(LIST, title="Fixture", field_plan=[dict(field=k, value=v) for k, v in fields])
    pending = memory["pending"]
    name, value = pending[0]["field"], pending[0]["value"]
    if not observation["windows"]:
        return reply(LIST, title="Fixture")
    if not observation["controls"]:
        return reply(INSPECT, window=observation["windows"][0]["ref"])
    ref = next(row["ref"] for row in observation["controls"] if row["name"] == name)
    if not observation["capabilities"]:
        return reply(CAPABILITIES, control=ref)
    tool = SET_VALUE_AND_CONTINUE if len(pending) > 1 else SET_VALUE
    return reply(tool, control=ref, value=value)


@pytest.fixture
def sequence(configured):
    planner, adapter = configured
    adapter.generate.side_effect = decide
    form = Form()
    worker = DesktopWorker(lambda: nullcontext(form))
    ctl = ExecutionController(AgentStore(planner.service.store), ToolExecutor(worker), planner=planner)
    yield ctl, form, adapter
    ctl.close()
    worker.close()


def fill(ctl, values=VALUES[:2], *, access="full"):
    goal = "；".join(f"{name}={value}" for name, value in zip(NAMES, values))
    return ctl.create_task(uid(), goal, mode="auto", access=access)["task"]["task_id"]


@contextmanager
def in_flight(ctl, form, method, after_writes):
    """Hold exactly one desktop call while the controller receives a user command."""
    original = getattr(form, method)
    entered, release = Event(), Event()

    def hold(*args, **kwargs):
        if form.calls == after_writes and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(*args, **kwargs)

    setattr(form, method, hold)
    try:
        tid = fill(ctl)
        assert entered.wait(5)
        yield tid
    finally:
        release.set()
        setattr(form, method, original)


def wait_for_settlement(ctl, tid):
    # PAUSED, cancellation and UNKNOWN can precede settlement of the native call.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        detail = ctl.get_task(tid)
        task = detail["task"]
        if not task["active_execution_id"] and not task["active_verification_id"]:
            return detail
        time.sleep(0.01)
    pytest.fail("Desktop call did not settle")


@pytest.mark.parametrize("local_forms", [True, False])
def test_full_sequence(sequence, local_forms):
    ctl, form, adapter = sequence
    ctl.loop.planner.local_forms = local_forms
    tid = fill(ctl, VALUES)
    detail = wait_for(ctl, tid, "COMPLETED")
    assert [step["tool_id"] for step in detail["steps"]] == [LIST, INSPECT, CAPABILITIES, SET_VALUE] * 3
    assert form.writes == list(enumerate(VALUES))
    assert all((i + 1, i) in form.reads for i in range(3))
    assert {i for count, i in form.reads if count == 3} == {0, 1, 2}
    grants = [a for a in detail["authorizations"] if a["risk_level"] == "HIGH"]
    assert len(grants) == 3 and all(a["status"] == "CONSUMED" for a in grants)
    writes = detail["steps"][3::4]
    result = detail["task"]["result"]
    assert result["mode"] == "auto_value_sequence" and result["verification_status"] == "VERIFIED"
    assert len(result["checks"]) == 3
    for i, (step, check) in enumerate(zip(writes, result["checks"], strict=True)):
        expected = {**step["verification"], "fresh": True, "observed": VALUES[i]}
        assert check == {"step_id": step["step_id"], "evidence": expected}
        if i < 2:
            assert step["continue_after_verify"] and step["verified_evidence"] == expected
            scope = grants[i]["requested_scope"]
            assert scope["continue_after_verify"] and grants[i]["granted_scope"] == scope

    prompts = [call.args[1].messages[-1].content for call in adapter.generate.call_args_list]
    assert len(prompts) == (1 if local_forms else 12)
    assert all(key not in raw for raw in prompts for key in ('"hwnd"', '"pid"', '"runtime_id"', '"step_id"'))
    if local_forms:
        assert not any(json.loads(prompts[0])[key] for key in ("windows", "controls", "capabilities"))
        return
    for i in (1, 2):
        new_round = json.loads(prompts[i * 4])
        assert not any(new_round[k] for k in ("windows", "controls", "capabilities", "sources", "previous_title_queries"))
        assert new_round["working_memory"] == {
            "mode": "fields", "pending": detail["steps"][0]["field_plan"][i:],
            "verified": [{"field": field, "evidence": f"e{j}"} for j, field in enumerate(NAMES[:i], 1)],
        }


@pytest.mark.parametrize("duplicate", [False, True])
def test_initial_window_choice_returns_to_model_but_indistinguishable_titles_cannot_authorize(sequence, duplicate):
    ctl, form, adapter = sequence
    other = {**form.window(), "hwnd": 77, "title": "Fixture" if duplicate else "Fixture preview"}
    form.list_windows = lambda title, max_windows: {"windows": [other, form.window()], "truncated": False}
    adapter.generate.side_effect = [
        reply(LIST, title="Fixture", field_plan=[dict(field=k, value=v) for k, v in zip(NAMES, VALUES)]),
        reply(INSPECT, window="w2"),
    ]
    detail = wait_for(ctl, fill(ctl, VALUES), "FAILED" if duplicate else "COMPLETED")
    assert adapter.generate.call_count == 2
    view = json.loads(adapter.generate.call_args.args[1].messages[-1].content)
    assert len(view["windows"]) == 2 and not view["controls"]
    assert "hwnd" not in view["windows"][0]
    if duplicate:
        assert detail["task"]["error"]["code"] == "PLANNER_PLAN_MISMATCH"
        assert not form.writes and all(a["risk_level"] != "HIGH" for a in detail["authorizations"])
    else:
        assert form.writes == list(enumerate(VALUES))
        assert all(s["input"]["target"]["hwnd"] == 9 for s in detail["steps"] if s["tool_id"] == INSPECT)


def test_model_can_correct_initial_empty_search_once_then_local_refresh_keeps_the_correction(sequence):
    ctl, form, adapter = sequence
    searches = []

    def search(title, max_windows):
        searches.append(title)
        return {"windows": [form.window()] if title == "Fixture" else [], "truncated": False}

    form.list_windows = search
    adapter.generate.side_effect = [
        reply(LIST, title="No results", field_plan=[dict(field=k, value=v) for k, v in zip(NAMES, VALUES)]),
        reply(LIST, title="Fixture"),
    ]
    wait_for(ctl, fill(ctl, VALUES), "COMPLETED")
    assert searches == ["No results", "Fixture", "Fixture", "Fixture"]
    assert form.writes == list(enumerate(VALUES)) and adapter.generate.call_count == 2


@pytest.mark.parametrize("query", [None, "Fixt"])
def test_natural_goal_does_not_assume_a_single_partial_or_unfiltered_window_is_the_target(sequence, query):
    ctl, form, adapter = sequence
    adapter.generate.side_effect = [
        reply(LIST, title=query, field_plan=[dict(field=k, value=v) for k, v in zip(NAMES, VALUES)]),
        reply("stop"),
    ]
    tid = ctl.create_task(uid(), "在配送表单填写城市成都、区域青羊区、备注：  🚚 到货后通知",
                          mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_STOPPED"
    assert adapter.generate.call_count == 2 and not form.writes


@pytest.mark.parametrize("method", ["inspect", "capabilities"])
def test_title_change_with_same_window_id_stops_before_grant(sequence, method):
    ctl, form, _ = sequence
    read = getattr(form, method)

    def switched(*args, **kwargs):
        output = read(*args, **kwargs)
        output["window"]["title"] = "Fixture - another order"
        return output

    setattr(form, method, switched)
    detail = wait_for(ctl, fill(ctl), "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_PLAN_MISMATCH"
    assert not form.writes and all(a["risk_level"] == "LOW" for a in detail["authorizations"])


@pytest.mark.parametrize("method", ["list_windows", "inspect", "capabilities"])
def test_resume_before_first_write_rejects_replacement_window(sequence, method):
    ctl, form, _ = sequence
    with in_flight(ctl, form, method, 0) as tid:
        paused = ctl.pause_task(uid(), tid)
        assert paused["task"]["active_execution_id"]
    # Only replace the window after the original observation has been recorded.
    settled = wait_for_settlement(ctl, tid)
    assert settled["task"]["status"] == "PAUSED"
    assert settled["steps"][-1]["status"] == "SUCCEEDED"
    original = form.window
    form.window = lambda: {**original(), "hwnd": 88}
    ctl.resume_task(uid(), tid)
    detail = wait_for(ctl, tid, "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_PLAN_MISMATCH"
    assert not form.writes and all(a["risk_level"] == "LOW" for a in detail["authorizations"])


@pytest.mark.parametrize("key", ["hwnd", "pid"])
@pytest.mark.parametrize("when", ["during_readback", "next_search"])
def test_same_title_cannot_redirect_the_rest_of_a_form(sequence, key, when):
    ctl, form, adapter = sequence
    window = form.window

    def current():
        replaced = form.writes if when == "during_readback" else form.refreshed.is_set()
        return {**window(), **({key: 70} if replaced else {})}

    form.window = current
    if when == "during_readback":
        detail = wait_for(ctl, fill(ctl), "UNKNOWN")
        assert detail["task"]["recovery_required"]
    else:
        detail = wait_for(ctl, fill(ctl), "FAILED")
        assert detail["task"]["error"]["code"] == "PLANNER_PLAN_MISMATCH"
    assert form.writes == [(0, VALUES[0])] and adapter.generate.call_count == 1
    assert sum(a["risk_level"] == "HIGH" for a in detail["authorizations"]) == 1


def test_channel_revision_still_checked_before_a_local_write(sequence):
    ctl, form, adapter = sequence
    service = ctl.loop.planner.service
    channel = service.list_channels()[0]
    capabilities = form.capabilities

    def change(*args, **kwargs):
        service.update_channel(channel.id, {"model_id": "changed"})
        return capabilities(*args, **kwargs)

    form.capabilities = change
    tid = ctl.create_task(uid(), "城市=成都；区域=青羊区", mode="auto", access="full",
                          planner_model=selection(channel))["task"]["task_id"]
    detail = wait_for(ctl, tid, "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_SELECTION_INVALID"
    assert not form.writes and adapter.generate.call_count == 1


@pytest.mark.parametrize("decision, status", [("grant", "COMPLETED"), ("deny", "CANCELLED"), ("edit", "FAILED")])
def test_each_write_needs_its_own_decision(sequence, decision, status):
    ctl, form, _ = sequence
    tid = fill(ctl, access="confirm")
    first = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"][-1]
    assert not form.writes and first["status"] == "PENDING"
    ctl.decide_authorization(uid(), tid, first["authorization_id"], "grant")
    assert form.refreshed.wait(5)  # The first grant may briefly still show AWAITING_CONFIRMATION.
    detail = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
    consumed, current = [a for a in detail["authorizations"] if a["risk_level"] == "HIGH"]
    assert consumed["status"] == "CONSUMED" and current["status"] == "PENDING"
    assert current["authorization_id"] != first["authorization_id"]
    assert current["requested_scope"]["input"]["value"] == VALUES[1]
    assert form.writes == [(0, VALUES[0])]
    if decision == "edit":
        form.values[1] = "用户正在修改"
    ctl.decide_authorization(uid(), tid, current["authorization_id"], "deny" if decision == "deny" else "grant")
    final = wait_for(ctl, tid, status)
    assert final["steps"][3]["verified_evidence"]["observed"] == VALUES[0]
    assert form.writes == list(enumerate(VALUES[:2 if status == "COMPLETED" else 1]))
    if decision == "edit":
        assert final["task"]["error"]["code"] == "PRECONDITION_CHANGED"
        assert form.values[1] == "用户正在修改"


@pytest.mark.parametrize("after", [1, 2])
def test_first_field_mismatch_prevents_completion(sequence, after):
    ctl, form, adapter = sequence
    form.invalidate_first_after = after
    detail = wait_for(ctl, fill(ctl), "FAILED")
    assert detail["task"]["result"]["verification_status"] == "FAILED"
    assert form.writes == list(enumerate(VALUES[:after]))
    assert adapter.generate.call_count == 1
    assert (after, 0) in form.reads


@pytest.mark.parametrize("edit_while_paused", [False, True])
def test_uncertain_intermediate_write_needs_read_only_recovery_and_explicit_resume(sequence, edit_while_paused):
    ctl, form, adapter = sequence
    tid = fill(ctl, ["unknown", VALUES[1]])  # Fixture performs the write but reports UNKNOWN.
    assert wait_for(ctl, tid, "UNKNOWN")["task"]["recovery_required"]
    recovered = ctl.recover_task(uid(), tid)
    assert recovered["task"]["status"] == "PAUSED" and recovered["steps"][-1]["status"] == "UNKNOWN"
    assert form.writes == [(0, "unknown")] and adapter.generate.call_count == 1
    if edit_while_paused:
        form.values[0] = "已修改"
    ctl.resume_task(uid(), tid)
    final = wait_for(ctl, tid, "FAILED" if edit_while_paused else "COMPLETED")
    assert final["executions"][3]["status"] == "UNKNOWN"
    assert form.writes == [(0, "unknown")] + ([] if edit_while_paused else [(1, VALUES[1])])
    assert form.reads.count((1, 0)) >= 2


@pytest.mark.parametrize("stale", [True, False])
def test_cannot_use_stale_ref_or_overwrite_verified_field(sequence, stale):
    ctl, form, adapter = sequence
    ctl.loop.planner.local_forms = False

    def unsafe(channel, request, credential):
        observation = json.loads(request.messages[-1].content)
        if observation["working_memory"].get("verified"):
            if stale:
                return reply(SET_VALUE, control="c2", value="覆盖")
            if observation["controls"]:
                field = next(row for row in observation["controls"] if row["name"] == NAMES[0])
                if not observation["capabilities"]:
                    return reply(CAPABILITIES, control=field["ref"])
                return reply(SET_VALUE, control=field["ref"], value="覆盖")
        return decide(channel, request, credential)

    adapter.generate.side_effect = unsafe
    detail = wait_for(ctl, fill(ctl), "FAILED")
    assert detail["task"]["error"]["code"] == ("PLANNER_INVALID_RESPONSE" if stale else "PLANNER_NO_PROGRESS")
    assert form.writes == [(0, VALUES[0])]
    assert len([a for a in detail["authorizations"] if a["risk_level"] == "HIGH"]) == 1


@pytest.mark.parametrize("scenario", ["mismatch", "resume", "cancel"])
def test_control_during_intermediate_readback(sequence, scenario):
    ctl, form, adapter = sequence
    if scenario == "mismatch":
        form.invalidate_first_after = 1
    with in_flight(ctl, form, "capabilities", after_writes=1) as tid:
        action = ctl.cancel_task if scenario == "cancel" else ctl.pause_task
        assert action(uid(), tid)["task"]["active_verification_id"]
    detail = wait_for_settlement(ctl, tid)
    assert form.writes == [(0, VALUES[0])] and adapter.generate.call_count == 1
    if scenario == "mismatch":
        assert detail["task"]["status"] == "FAILED"
        assert detail["task"]["result"]["evidence"]["observed"] == "联动改写"
    elif scenario == "cancel":
        assert detail["task"]["status"] == "CANCELLED"
    else:
        assert detail["task"]["status"] == "PAUSED"
        ctl.resume_task(uid(), tid)
        wait_for(ctl, tid, "COMPLETED")
        assert form.writes == list(enumerate(VALUES[:2]))
        assert form.reads.count((1, 0)) >= 2


def test_pause_during_final_pass_requires_full_recheck_and_identifies_changed_field(sequence):
    ctl, form, _ = sequence
    with in_flight(ctl, form, "capabilities", after_writes=2) as tid:
        assert ctl.pause_task(uid(), tid)["task"]["active_verification_id"]
    paused = wait_for(ctl, tid, "PAUSED")
    first, second = [step["step_id"] for step in paused["steps"][3::4]]
    assert paused["task"]["result"]["mode"] == "auto_step_condition"
    assert (2, 1) in form.reads and (2, 0) not in form.reads
    events = ctl.list_events(tid, limit=500)
    assert [e["data"]["step_id"] for e in events if e["type"] == "verification.completed"] == [first]
    assert [e["data"]["step_id"] for e in events if e["type"] == "verification.interrupted"] == [second]
    form.values[0] = "用户修改城市"
    ctl.resume_task(uid(), tid)
    result = wait_for(ctl, tid, "FAILED")["task"]["result"]
    assert result["verification_status"] == "FAILED"
    assert result["evidence"]["observed"] == "用户修改城市"
    assert form.reads.count((2, 1)) >= 2 and (2, 0) in form.reads
    assert form.writes == list(enumerate(VALUES[:2]))
    failures = [e for e in ctl.list_events(tid, limit=500) if e["type"] == "verification.failed"]
    assert [e["data"]["step_id"] for e in failures] == [first]


def test_recovery_cannot_reclassify_rejected_write_as_success(sequence):
    ctl, form, _ = sequence
    with in_flight(ctl, form, "set_value", after_writes=1) as tid:
        assert ctl.pause_task(uid(), tid)["task"]["status"] == "UNKNOWN"
        form.values[1] = VALUES[1]  # Another actor, not the pending tool, set the requested value.
    detail = wait_for_settlement(ctl, tid)
    assert detail["task"]["status"] == "UNKNOWN"
    assert detail["steps"][-1]["status"] == detail["executions"][-1]["status"] == "FAILED"
    assert detail["executions"][-1]["error"]["code"] == "PRECONDITION_CHANGED"
    recovered = ctl.recover_task(uid(), tid)
    assert recovered["task"]["status"] == "FAILED"
    assert recovered["task"]["error"]["code"] == "PRECONDITION_CHANGED"
    assert form.writes == [(0, VALUES[0])]


def test_late_verification_cannot_change_the_next_approval(sequence, monkeypatch):
    ctl, form, _ = sequence
    original = ctl.executor.verify
    registered = Event()
    callbacks = []

    def timeout(step, request_id, *, on_submitted, baseline):
        assert baseline == {"name": NAMES[0], "automation_id": "field0"}
        on_submitted()
        return {"verification_status": "UNKNOWN", "work_may_continue": True}

    def register(request_id, callback):
        callbacks.append(callback)
        registered.set()
        return True

    monkeypatch.setattr(ctl.executor, "verify", timeout)
    monkeypatch.setattr(ctl.executor, "on_late_result", register)
    tid = fill(ctl, access="confirm")
    first = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"][-1]
    ctl.decide_authorization(uid(), tid, first["authorization_id"], "grant")
    assert registered.wait(3)
    monkeypatch.setattr(ctl.executor, "verify", original)
    assert ctl.recover_task(uid(), tid)["task"]["status"] == "PAUSED"
    ctl.resume_task(uid(), tid)
    second = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
    callbacks[0]({"verification_status": "FAILED", "evidence": {"observed": "旧值"}})
    assert ctl.get_task(tid) == second
    ctl.decide_authorization(uid(), tid, second["authorizations"][-1]["authorization_id"], "grant")
    wait_for(ctl, tid, "COMPLETED")
    assert form.writes == list(enumerate(VALUES[:2]))


def test_matching_value_does_not_license_more_writes_while_provider_may_still_change_it(sequence, monkeypatch):
    ctl, form, adapter = sequence
    original = form.set_value

    def pending(*args, **kwargs):
        return {**original(*args, **kwargs), "work_may_continue": True}

    monkeypatch.setattr(form, "set_value", pending)
    tid = fill(ctl, ["unknown", VALUES[1]])
    assert wait_for(ctl, tid, "UNKNOWN")["executions"][-1]["work_may_continue"]
    recovered = ctl.recover_task(uid(), tid)
    assert recovered["task"]["status"] == "UNKNOWN"
    assert recovered["steps"][-1]["verified_evidence"] is None
    assert (1, 0) in form.reads and form.writes == [(0, "unknown")]
    assert adapter.generate.call_count == 1
