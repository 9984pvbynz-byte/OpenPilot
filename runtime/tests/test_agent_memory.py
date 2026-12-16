"""Task memory tests use the real planner/controller and an isolated, rearranging form."""

from copy import copy
import json
from threading import Event

import pytest

from openpilot_runtime.agent.planner import SET_VALUE_AND_CONTINUE
from openpilot_runtime.agent.tools import CAPABILITIES, INSPECT, LIST, SET_VALUE
from test_agent_loop import uid, wait_for
from test_agent_planner import configured, history, rejects, reply
from test_agent_sequence import NAMES, VALUES, decide, fill, sequence

PLAN = [dict(field=name, value=value) for name, value in zip(NAMES, VALUES)]
GOAL = "；".join(f"{item['field']}={item['value']}" for item in PLAN)


@pytest.mark.parametrize("items", [
    [], PLAN[:1], [PLAN[0], PLAN[0]], [PLAN[0], {"field": "住宅", "value": "成都"}],
    [PLAN[0], {"field": "区域", "value": "改值"}], [PLAN[0], {"field": "区域", "value": ""}],
])
def test_only_distinct_requests_from_the_goal_can_be_planned(configured, items):
    planner, adapter = configured
    detail = history()
    detail["task"]["goal"] = "把城市改为成都，区域改为青羊区"
    adapter.generate.return_value = reply(LIST, field_plan=items)
    rejects(planner, detail, "PLANNER_PLAN_MISMATCH")


@pytest.mark.parametrize("items", [
    None, PLAN[:2], PLAN[::-1], [dict(PLAN[0], value=VALUES[1]), *PLAN[1:]],
])
def test_literal_goals_cannot_be_downgraded_or_reassigned(configured, items):
    planner, adapter = configured
    detail = history()
    detail["task"]["goal"] = GOAL
    adapter.generate.return_value = reply(LIST, field_plan=items)
    rejects(planner, detail, "PLANNER_PLAN_MISMATCH")


def test_natural_language_goal_accepts_an_explicit_literal_plan(sequence):
    ctl, form, adapter = sequence

    def plan(channel, request, credential):
        if json.loads(request.messages[-1].content)["working_memory"]["mode"] == "unplanned":
            return reply(LIST, title="Fixture", field_plan=PLAN[:2])
        return decide(channel, request, credential)

    adapter.generate.side_effect = plan
    goal = "把城市改为成都，区域改为青羊区"
    tid = ctl.create_task(uid(), goal, mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "COMPLETED")
    assert detail["task"]["goal"] == goal and detail["steps"][0]["field_plan"] == PLAN[:2]
    assert form.writes == list(enumerate(VALUES[:2]))
    assert adapter.generate.call_count == 1


def test_nested_credential_echo_is_rejected_before_accepting_a_plan(configured):
    planner, adapter = configured
    secret = uid()
    planner.service.set_credential(planner.service.list_channels()[0].id, secret)
    planner.service.credentials.get.return_value = secret
    response = reply(LIST, field_plan=[PLAN[0], dict(PLAN[1], value=secret)])
    adapter.generate.return_value = response.model_copy(update={
        "text": response.text.replace(secret, "\\u%04x" % ord(secret[0]) + secret[1:])})
    rejects(planner, history())


@pytest.mark.parametrize("attempt", ["finish_first", "skip_middle", "rewrite", "extend", "change_value"])
def test_inconsistent_decision_never_obtains_a_grant(sequence, attempt):
    ctl, form, adapter = sequence
    # Exercise the untrusted model path even when a local step would be unambiguous.
    ctl.loop.planner.local_forms = False

    def interfere(channel, request, credential):
        view = json.loads(request.messages[-1].content)
        memory = view["working_memory"]
        remaining = len(memory.get("pending", []))
        if attempt == "rewrite" and remaining == 2:
            return reply(LIST, field_plan=PLAN[1:])
        if attempt == "skip_middle" and remaining == 2 and view["controls"]:
            ref = next(row["ref"] for row in view["controls"] if row["name"] == NAMES[2])
            if not view["capabilities"]:
                return reply(CAPABILITIES, control=ref)
            return reply(SET_VALUE_AND_CONTINUE, control=ref, value=VALUES[1])
        if view["capabilities"]:
            ref = view["capabilities"][0]["control"]
            if attempt == "finish_first" and remaining == 3:
                return reply(SET_VALUE, control=ref, value=VALUES[0])
            if attempt == "extend" and remaining == 1:
                return reply(SET_VALUE_AND_CONTINUE, control=ref, value=VALUES[2])
            if attempt == "change_value" and remaining == 2:
                return reply(SET_VALUE_AND_CONTINUE, control=ref, value=VALUES[2])
        return decide(channel, request, credential)

    adapter.generate.side_effect = interfere
    detail = wait_for(ctl, fill(ctl, VALUES), "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_PLAN_MISMATCH"
    count = {"finish_first": 0, "extend": 2}.get(attempt, 1)
    assert form.writes == list(enumerate(VALUES[:count]))
    assert len([a for a in detail["authorizations"] if a["risk_level"] == "HIGH"]) == count


@pytest.mark.parametrize("local_forms", [True, False])
@pytest.mark.parametrize("after", [LIST, INSPECT, CAPABILITIES])
def test_resume_refreshes_the_view_without_losing_verified_progress(sequence, after, local_forms):
    ctl, form, adapter = sequence
    ctl.loop.planner.local_forms = local_forms
    plan = ctl.loop.planner.plan
    blocked, release = Event(), Event()
    views = []

    def pause_once(detail, observed):
        # Inspect the same projection in both modes without narrowing live refs.
        view = json.loads(copy(observed).prompt(detail["task"]["goal"]))
        views.append(view)
        last = CAPABILITIES if view["capabilities"] else INSPECT if view["controls"] else LIST if view["windows"] else None
        if not blocked.is_set() and view["working_memory"].get("verified") and last == after:
            blocked.set()
            assert release.wait(5)
        return plan(detail, observed)

    ctl.loop.planner.plan = pause_once
    tid = fill(ctl)
    try:
        assert blocked.wait(5)
        paused = ctl.pause_task(uid(), tid)
        assert paused["task"]["status"] == "PAUSED"
        assert form.writes == [(0, VALUES[0])]
        before = len(views)
        ctl.resume_task(uid(), tid)
    finally:
        release.set()
    result = wait_for(ctl, tid, "COMPLETED")
    expired, = [step for step in result["steps"] if step["view_expired"]]
    assert expired["tool_id"] == after
    assert [step["tool_id"] for step in result["steps"][-4:]] == [LIST, INSPECT, CAPABILITIES, SET_VALUE]
    assert views[before]["working_memory"] == views[before - 1]["working_memory"] == {
        "mode": "fields", "pending": PLAN[1:2], "verified": [{"field": NAMES[0], "evidence": "e1"}],
    }
    assert not any(views[before][key] for key in ("windows", "controls", "capabilities", "sources", "previous_title_queries"))
    assert form.writes == list(enumerate(VALUES[:2]))
    assert adapter.generate.call_count == (1 if local_forms else len(views))


def test_checklist_compaction_keeps_identical_values_bound_to_different_fields(sequence):
    ctl, form, adapter = sequence
    ctl.loop.planner.local_forms = False
    values = ["🟢" * 500 + " ", "🟢" * 500 + " ", "  待办"]
    detail = wait_for(ctl, fill(ctl, values), "COMPLETED")
    assert form.writes == list(enumerate(values))
    views = [json.loads(call.args[1].messages[-1].content) for call in adapter.generate.call_args_list]
    assert all(view["goal"] == detail["task"]["goal"] for view in views)
    memory = views[-1]["working_memory"]
    assert memory["pending"] == [{"field": NAMES[2], "value": values[2]}]
    assert memory["verified"] == [{"field": NAMES[i], "evidence": f"e{i+1}"} for i in range(2)]
    assert len(json.dumps(memory)) < len(json.dumps(views[1]["working_memory"]))
    assert [c["step_id"] for c in detail["task"]["result"]["checks"]] == [
        step["step_id"] for step in detail["steps"] if step["tool_id"] == SET_VALUE]


def test_unplanned_continuation_needs_an_initial_checklist(configured):
    planner, adapter = configured
    adapter.generate.return_value = reply(SET_VALUE_AND_CONTINUE, control="c1", value="新文本")
    rejects(planner, history(3), "PLANNER_PLAN_MISMATCH")


def test_non_model_planner_cannot_bypass_the_plan(sequence):
    ctl, form, _ = sequence
    model = ctl.loop.planner

    def skip_ahead(detail):
        if len(detail["steps"]) == 3:
            observed = detail["steps"][-1]["input"]
            return SET_VALUE, {**observed, "value": VALUES[0]}
        return model(detail)

    ctl.loop.planner = skip_ahead
    task = wait_for(ctl, fill(ctl), "FAILED")["task"]
    assert task["error"]["code"] == "PLANNER_PLAN_MISMATCH" and not form.writes


@pytest.mark.parametrize("issue", ["ambiguous", "truncated", "warning"])
def test_incomplete_or_ambiguous_form_cannot_authorize_a_write(sequence, issue):
    ctl, form, _ = sequence
    inspect = form.inspect

    def incomplete(*args, **kwargs):
        result = inspect(*args, **kwargs)
        if issue == "ambiguous":
            result["root"]["children"][-1]["automation_id"] = NAMES[0]
        elif issue == "truncated":
            result["truncated"] = True
        else:
            result["warnings"] = [{"code": "CONTROL_UNAVAILABLE", "count": 1}]
        return result

    form.inspect = incomplete
    detail = wait_for(ctl, fill(ctl), "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_PLAN_MISMATCH"
    assert not form.writes and all(a["risk_level"] != "HIGH" for a in detail["authorizations"])


@pytest.mark.parametrize("issue", ["identity_at_limit", "changed_between_observations"])
def test_field_identity_must_be_complete_and_consistent_before_authorization(sequence, issue):
    ctl, form, _ = sequence
    original = form.control
    capabilities = form.capabilities

    def changed(target, control):
        result = capabilities(target, control)
        result["control"]["automation_id"] = "replaced"
        return result

    if issue == "identity_at_limit":
        form.control = lambda runtime_id: {**original(runtime_id), "automation_id": "字" * 256}
    else:
        form.capabilities = changed
    detail = wait_for(ctl, fill(ctl), "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_PLAN_MISMATCH"
    assert not form.writes and all(a["risk_level"] != "HIGH" for a in detail["authorizations"])


def test_same_id_and_value_do_not_authorize_a_different_field_after_pause(sequence):
    ctl, form, _ = sequence
    tid = fill(ctl, access="confirm")
    pending = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"][-1]
    ctl.pause_task(uid(), tid)
    original = form.control
    form.control = lambda runtime_id: {**original(runtime_id), "name": "表单已切换"}
    ctl.resume_task(uid(), tid)
    ctl.decide_authorization(uid(), tid, pending["authorization_id"], "grant")
    final = wait_for(ctl, tid, "FAILED")
    assert final["task"]["error"]["code"] == "PRECONDITION_CHANGED"
    assert not form.writes


def test_final_readback_of_reused_id_is_not_completion_evidence(sequence):
    ctl, form, _ = sequence
    original = form.control

    def replaced(runtime_id):
        row = original(runtime_id)
        if form.calls == 2 and runtime_id[-1] == 0:
            row["automation_id"] = "reused"
        return row

    form.control = replaced
    tid = fill(ctl)
    detail = wait_for(ctl, tid, "UNKNOWN")
    assert detail["task"]["result"]["evidence"] is None
    assert ctl.recover_task(uid(), tid)["task"]["status"] == "UNKNOWN"
    assert form.writes == list(enumerate(VALUES[:2]))
