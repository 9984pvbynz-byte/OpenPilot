"""Advance auto tasks off the HTTP workers. Only the controller can dispatch tools."""

import logging
from copy import deepcopy
from threading import Event, Lock, Thread
from uuid import uuid4

from ..desktop_activity import TurnInput
from ..desktop_apps import resolve_open_goal
from .catalog import local_goal
from .contracts import AgentError
from .history import materialize
from .planner import ModelPlanner, PlannedList, SET_VALUE_AND_CONTINUE
from .tools import AUTO_READS, LIST, OPEN_APP, SET_VALUE

LOGGER = logging.getLogger(__name__)
_FAILURES = {
    "PLANNER_INVALID_RESPONSE": "The model did not select a valid observed action.",
    "PLANNER_SELECTION_INVALID": "The selected planning channel or model is no longer available.",
    "PLANNER_NO_PROGRESS": "The model repeated an observation without progress.",
    "PLANNER_PLAN_MISMATCH": "The action does not match the task checklist.",
    "PLANNER_HISTORY_CHANGED": "The task history changed while the model was planning.",
    "PLANNER_CONTEXT_LIMIT": "The observations exceed the planning context.",
    "PLANNER_UNAVAILABLE": "The planning model could not supply a decision.",
    "PLANNER_STOPPED": "The model could not determine a verifiable next action.",
    "TASK_HISTORY_LIMIT": "The task history reached its size limit.",
    "AGENT_BUSY": "No automatic task worker was available.",
    "AGENT_LOOP_FAILED": "The automatic task could not continue.",
}


def automatic(task: dict) -> bool:
    return task["metadata"].get("agent_mode") == "auto"


class AgentLoop:
    def __init__(self, controller, planner, maximum=4, *, reuse_detail=True, activity=None):
        self.controller, self.planner = controller, planner
        self.activity = activity
        self._reuse_detail = reuse_detail
        self._lock = Lock()
        self._closed = False
        self._maximum = maximum
        # A grant/resume can arrive as the previous turn is about to return.
        # Coalesce those wakeups, never create two drivers for the same task.
        self._running: dict[str, tuple[int, TurnInput | None] | None] = {}

    def close(self):
        with self._lock:
            self._closed = True

    def wake(self, task):
        task_id = task["task_id"]
        with self._lock:
            if self._closed:
                return
            # Record the new click now, not after an old model call returns.
            turn = (task["version"], TurnInput(self.activity) if self.activity else None)
            if task_id in self._running:
                self._running[task_id] = turn
                return
            if len(self._running) < self._maximum:
                self._running[task_id] = turn
                try:
                    Thread(target=self._run, args=(task_id,), name="agent-loop", daemon=True).start()
                    return
                except RuntimeError:
                    del self._running[task_id]
        self._fail(task, "AGENT_BUSY")

    def _run(self, task_id):
        while True:
            with self._lock:
                version, turn_input = self._running[task_id]
                self._running[task_id] = None
            done = Event()
            try:
                self._advance(task_id, version=version, turn_input=turn_input, done=done)
            except Exception:
                # Storage/shutdown failures may also preclude a durable error.
                LOGGER.warning("Agent loop interrupted task_id=%s", task_id)
            finally:
                done.set()
            with self._lock:
                if self._closed or self._running[task_id] is None:
                    del self._running[task_id]
                    return

    def _input_watch(self, task_id, turn_input, done, planning_version):
        # At most one watcher per running turn. A version is exposed only
        # during planning, never during dispatch, confirmation or verification.
        while not done.wait(0.1):
            with self._lock:
                if self._closed or self._running.get(task_id) is not None:
                    return
                version = planning_version[0]
            if version is None:
                continue
            reason = turn_input.poll()
            if reason:
                try:
                    self.controller.pause_planning_for_input(task_id, version, reason)
                    return
                except AgentError as error:
                    if error.code == "AGENT_STOPPING":
                        return
                    if error.code != "STALE_DECISION":
                        raise

    def _next(self, detail):
        return self.controller.core.next_action(detail)

    def _advance(self, task_id, *, version=None, turn_input=None, done=None):
        controller = self.controller
        detail = None
        planning_version = [None]
        watching = False
        while True:
            with self._lock:
                if self._closed:
                    return
            # A fresh wake always reads SQLite. Within this turn, every command
            # checks the returned version again before it can apply a decision.
            if detail is None or not self._reuse_detail:
                detail = controller.loop_snapshot(task_id) if self._reuse_detail else controller.get_task(task_id)
            task = detail["task"]
            if version is not None and task["version"] != version:
                return
            version = None
            try:
                action = self._next(detail)
                if action == "WAIT":
                    return
                if action == "EXECUTE":
                    detail = controller.execute_step(str(uuid4()), task_id, detail["steps"][-1]["step_id"],
                                                     expected_version=task["version"], turn_input=turn_input)
                    continue
                if action == "VERIFY":
                    detail = controller.verify_task(str(uuid4()), task_id, expected_version=task["version"])
                    if detail["task"]["status"] == "PLANNING":
                        continue
                    return
                if action != "PLAN":
                    self._fail(task, "AGENT_LOOP_FAILED")
                    return
                snapshot = controller.begin_planning(task_id, task["version"])
                task = snapshot["task"]
                if not snapshot["steps"] and (local := local_goal(task["goal"])):
                    detail = controller.prepare_step(str(uuid4()), task_id, *local,
                                                     expected_version=task["version"], planned_from=snapshot)
                    continue
                app_id = resolve_open_goal(task["goal"]) if not snapshot["steps"] else None
                if app_id:
                    detail = controller.prepare_step(str(uuid4()), task_id, OPEN_APP, {"app_id": app_id},
                                                     expected_version=task["version"], planned_from=snapshot)
                    continue
                if self.planner is None:
                    raise AgentError("PLANNER_UNAVAILABLE", "Planning is unavailable.")
                steps = snapshot["steps"]
                read_only = steps and ((steps[0].get("observation_plan") or {}).get("kind") in ("read", "compare")
                                       or steps[-1]["tool_id"] in AUTO_READS)
                monitor = turn_input if not read_only else None
                if monitor:
                    if reason := monitor.poll():
                        controller.pause_planning_for_input(task_id, task["version"], reason)
                        return
                    with self._lock:
                        planning_version[0] = task["version"]
                    if not watching:
                        Thread(target=self._input_watch, args=(task_id, monitor, done, planning_version),
                               name="agent-input", daemon=True).start()
                        watching = True
                try:
                    if type(self.planner) is ModelPlanner:
                        decision = self.planner.plan(snapshot, controller.observations.project(snapshot))
                    else:
                        decision = self.planner(materialize({**snapshot, "task": deepcopy(task)}))
                finally:
                    with self._lock:
                        planning_version[0] = None
                if monitor and (reason := monitor.poll()):
                    controller.pause_planning_for_input(task_id, task["version"], reason)
                    return
                if isinstance(decision, PlannedList):
                    detail = controller.prepare_step(str(uuid4()), task_id, LIST, decision.inputs,
                                                     expected_version=task["version"], field_plan=decision.field_plan,
                                                     observation_plan=decision.observation_plan,
                                                     planned_from=snapshot)
                    continue
                tool_id, inputs = decision
                continuing = tool_id == SET_VALUE_AND_CONTINUE
                detail = controller.prepare_step(str(uuid4()), task_id, SET_VALUE if continuing else tool_id, inputs,
                                                 expected_version=task["version"], continue_after_verify=continuing,
                                                 planned_from=snapshot)
            except AgentError as error:
                if error.code not in ("STALE_DECISION", "AGENT_STOPPING"):
                    self._fail(task, error.code)
                return
            except Exception:
                self._fail(task, "AGENT_LOOP_FAILED")
                return

    def _fail(self, snapshot, code):
        controller = self.controller
        task_id = snapshot["task_id"]
        command_id = str(uuid4())
        if code not in _FAILURES:
            code = "AGENT_LOOP_FAILED"

        def operation(db):
            task = controller.store.read(db, "tasks", task_id)
            if task["version"] != snapshot["version"] or task["status"] not in ("PLANNING", "VERIFYING", "AWAITING_CONFIRMATION"):
                return task  # A late error must not fail a paused, resumed or cancelled task.
            for grant in controller.store.open_grants(db, task_id):
                if grant["status"] in ("GRANTED", "PENDING"):
                    grant["status"] = "REVOKED"
                    controller.store.save(db, "authorizations", grant)
            task["error"] = {"code": code, "message": _FAILURES[code]}
            controller.store.emit(db, task, "agent.planning.failed", {"code": code}, command_id)
            target = "CANCELLED" if task["status"] == "AWAITING_CONFIRMATION" else "FAILED"
            controller.store.transition(db, task, target, command_id, code)
            return task
        controller._command(command_id, {"command": "fail_plan", "task_id": task_id}, operation)
