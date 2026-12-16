"""Compare incremental observations with fresh replay on isolated task histories."""

from contextlib import closing
from copy import copy, deepcopy
import json

import pytest

from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.history import HistoryRows, encode
from openpilot_runtime.agent.planner import ModelPlanner, ObservationCache, _Observations
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.tools import CAPABILITIES, LIST
from openpilot_runtime.model_provider.storage import ModelStore
from test_agent_loop import auto, plan, start, uid
from test_agent_planner import READ_PLAN, configured, history, reply
from test_agent_sequence import VALUES, fill, sequence


def snapshot(detail, task_id="fixture"):
    return {"task": {**detail["task"], "task_id": task_id},
            **{key: HistoryRows(map(encode, detail[key])) for key in ("steps", "executions")}}


@pytest.mark.parametrize("local_forms", [True, False])
def test_all_planner_inputs_match_full_replay_across_grants_and_checkpoints(sequence, monkeypatch, local_forms):
    ctl, form, adapter = sequence
    ctl.loop.wake = lambda _: None
    ctl.loop.planner.local_forms = local_forms
    plan_step = ctl.loop.planner.plan
    views = []
    applied = []
    original = _Observations._apply

    def observe(detail, observed):
        views.append(copy(observed).prompt(detail["task"]["goal"]))
        return plan_step(detail, observed)

    def track(self, task, step, execution):
        applied.append(step["step_id"])
        original(self, task, step, execution)

    with monkeypatch.context() as m:
        m.setattr(_Observations, "_apply", track)
        m.setattr(ctl.loop.planner, "plan", observe)
        tid = fill(ctl, VALUES, access="confirm")
        for _ in VALUES:
            ctl.loop._advance(tid)
            grant, = [a for a in ctl.list_authorizations(tid) if a["status"] == "PENDING"]
            ctl.decide_authorization(uid(), tid, grant["authorization_id"], "grant")
        ctl.loop._advance(tid)
    final = ctl.get_task(tid)
    assert final["task"]["status"] == "COMPLETED" and form.writes == list(enumerate(VALUES))
    assert applied == [step["step_id"] for step in final["steps"][:-1]]
    assert len(views) == len(final["steps"])
    prompts = [call.args[1].messages[-1].content for call in adapter.generate.call_args_list]
    assert prompts == (views[:1] if local_forms else views)
    for n, view in enumerate(views):
        prefix = {**final, "steps": final["steps"][:n], "executions": final["executions"][:n]}
        assert view == _Observations(prefix).prompt(final["task"]["goal"])


@pytest.mark.parametrize("change", ["old_step", "old_output", "duplicate", "shorter", "reordered"])
def test_only_a_matching_unambiguous_prefix_can_be_extended(change):
    cache = ObservationCache()
    source = deepcopy(history(2))
    cache.project(snapshot(source))
    if change == "old_step":
        source["steps"][0]["input"]["title"] = "other"
    elif change == "old_output":
        source["executions"][0]["output"]["windows"][0]["title"] = "changed"
    elif change == "duplicate":
        source["executions"].append({**source["executions"][0], "status": "FAILED"})
        with pytest.raises(AgentError) as caught:
            cache.project(snapshot(source))
        assert caught.value.code == "PLANNER_STOPPED"
        return
    elif change == "shorter":
        source = history(1)
    else:
        source["executions"].reverse()
    assert cache.project(snapshot(source)).prompt("goal") == _Observations(source).prompt("goal")


def test_observation_plan_rechecks_goal_and_rejects_late_plan_on_replay():
    cache = ObservationCache()
    source = history(1)
    source["steps"][0].update(observation_plan=READ_PLAN, input={"title": "临时", "max_windows": 200})
    cache.project(snapshot(source))
    with pytest.raises(AgentError):
        cache.project(snapshot({**source, "task": {"goal": "different"}}))
    source["steps"].append({**history(2)["steps"][1], "observation_plan": READ_PLAN})
    source["executions"].append(history(2)["executions"][1])
    for replay in (cache, ObservationCache()):
        with pytest.raises(AgentError) as caught:
            replay.project(snapshot(source))
        assert caught.value.code == "PLANNER_PLAN_MISMATCH"


def test_bad_suffix_cannot_mutate_prior_projection_or_other_tasks():
    cache = ObservationCache(maximum=2)
    prior = cache.project(snapshot(history(1)))
    bad = deepcopy(history(3))
    bad["executions"][2]["status"] = "FAILED"
    with pytest.raises(AgentError):
        cache.project(snapshot(bad))
    assert not prior.inspected and not prior.controls
    for task_id in ("b", "c", "fixture"):
        detail = deepcopy(history(3))
        detail["executions"][0]["output"]["windows"][0]["title"] = task_id
        view = cache.project(snapshot(detail, task_id))
        assert view.prompt("goal") == _Observations(detail).prompt("goal")
    assert cache.project(snapshot(history(1))).prompt("goal") == _Observations(history(1)).prompt("goal")


def test_hidden_refs_and_mutable_decisions_do_not_damage_future_turns(configured):
    model, adapter = configured
    cache = ObservationCache()
    detail = deepcopy(history(2))
    root = detail["executions"][1]["output"]["root"]
    root["children"][0]["name"] = "x" * 65_536
    large = snapshot(detail)
    view = cache.project(large)
    assert json.loads(view.prompt("goal"))["controls_truncated"] and "c2" not in view.controls
    assert "c2" in cache.project(large).controls
    adapter.generate.return_value = reply(CAPABILITIES, control="c1")
    _, decision = model.plan(large, cache.project(large))
    decision["control"]["runtime_id"].append(999)
    assert cache.project(large).controls["c1"]["runtime_id"] == root["runtime_id"]


def change_first_window(ctl, tid, *, add_other=False):
    """Simulate a separate writer that updates evidence without touching the task."""
    with closing(ModelStore(ctl.store.shared.path)) as database:
        other = AgentStore(database)
        with other.transaction() as db:
            row = other.history_rows(db, "tool_executions", tid)[0]
            assert row["tool_id"] == LIST
            windows = row["output"]["windows"]
            if add_other:
                windows.append({**windows[0], "hwnd": 77, "title": "Fixture preview"})
            else:
                windows[0]["title"] = "changed"
            other.save(db, "tool_executions", row)


@pytest.mark.parametrize("local_forms", [True, False])
@pytest.mark.parametrize("access", ["full", "confirm"])
def test_same_version_change_during_planning_blocks_stale_write(sequence, access, local_forms):
    ctl, form, _ = sequence
    ctl.loop.wake = lambda _: None
    ctl.loop.planner.local_forms = local_forms
    plan_step = ctl.loop.planner.plan
    tid = fill(ctl, access=access)

    def interfere(detail, observed):
        decision = plan_step(detail, observed)
        if observed.capabilities:
            change_first_window(ctl, tid)
        return decision

    ctl.loop.planner.plan = interfere
    ctl.loop._advance(tid)
    final = ctl.get_task(tid)
    assert final["task"]["status"] == "FAILED"
    assert final["task"]["error"]["code"] == "PLANNER_HISTORY_CHANGED"
    assert final["executions"][0]["output"]["windows"][0]["title"] == "changed"
    assert not form.writes and all(a["risk_level"] == "LOW" for a in final["authorizations"])


def test_begin_planning_uses_current_transaction_not_previous_loop_response(sequence):
    ctl, form, adapter = sequence
    ctl.loop.wake = lambda _: None
    ctl.loop.planner.local_forms = False
    tid = fill(ctl)
    begin = ctl.begin_planning

    def modify_before_third_turn(task_id, version):
        if adapter.generate.call_count == 2:
            change_first_window(ctl, task_id, add_other=True)
        return begin(task_id, version)

    ctl.begin_planning = modify_before_third_turn
    ctl.loop._advance(tid)
    prompt = json.loads(adapter.generate.call_args_list[2].args[1].messages[-1].content)
    assert [w["title"] for w in prompt["windows"]] == ["Fixture", "Fixture preview"]
    assert ctl.get_task(tid)["task"]["status"] == "COMPLETED" and len(form.writes) == 2


@pytest.mark.parametrize("subclass", [False, True])
def test_custom_planners_receive_detached_plain_json(auto, subclass):
    ctl, desktop = auto
    ctl.loop.wake = lambda _: None

    def custom(detail):
        assert json.loads(json.dumps(detail)) == detail
        decision = plan(detail)
        detail["task"]["metadata"].clear()
        if detail["steps"]:
            detail["steps"][0]["input"].clear()
            detail["executions"][0]["output"].clear()
            detail["authorizations"][0]["requested_scope"].clear()
        return decision

    class CustomPlanner(ModelPlanner):
        def __call__(self, detail):
            return custom(detail)

    ctl.loop.planner = CustomPlanner(None, None) if subclass else custom
    tid = start(ctl)
    ctl.loop._advance(tid)
    final = ctl.get_task(tid)
    assert final["task"]["status"] == "AWAITING_CONFIRMATION" and not desktop.calls
    assert final["task"]["metadata"]["agent_mode"] == "auto"
    assert final["executions"][0]["output"]["windows"]
    assert final["authorizations"][0]["requested_scope"]
