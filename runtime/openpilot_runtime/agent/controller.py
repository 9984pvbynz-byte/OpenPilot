"""Shared execution boundary for manual and model-selected task steps."""

from contextlib import contextmanager
import json
from threading import Lock, RLock
from uuid import uuid4

from ..desktop_activity import DesktopActivity, PAUSE_REASONS
from ..desktop_apps import resolve_open_goal
from ..windows_uia import DesktopError
from .authorization import expired, make_authorization, validate_grant
from .catalog import EXTENSIONS, local_goal
from .contracts import AgentError, FieldIntent, ObservationPlan, Task, TaskStep, ToolExecution, canonical_id, timestamp
from .decisions import AgentCore
from .desktop_route import requires_isolation
from .history import detail_bytes, materialize
from .loop import AgentLoop, automatic
from .observation_plan import check_observation_plan
from .ownership import ExecutionOwnership
from .planner import ModelPlanner, ObservationCache, PlannerModel, matches_value, require_observed_inputs, verified_checkpoint
from .state_machine import TERMINAL
from .storage import AgentStore, encode
from .tools import AUTO_READS, CAPABILITIES, COMPARE, INSPECT, INVOKE, LIST, OPEN_APP, QUOTE_TEXT, READ_TEXT, SET_VALUE
from .working_memory import check_plan, mismatch
from .window_actions import FOREGROUND

MAX_HISTORY_BYTES = 1_048_576
MAX_EXECUTION_RESULT_BYTES = 1_048_576
_DISPATCH_STATES = ("PLANNING", "AWAITING_CONFIRMATION", "EXECUTING")
_FOREGROUND = (INVOKE, SET_VALUE, OPEN_APP, *FOREGROUND)
_ISOLATION_ERROR = "This task requires an independent desktop. No action was taken on the current desktop."


def _has_plan(first):
    return bool(first.get("field_plan") or first.get("observation_plan"))


class ExecutionController:
    def __init__(self, store: AgentStore, executor, ownership: ExecutionOwnership | None = None, *,
                 planner=None, core: AgentCore | None = None, reuse_detail=True, activity: DesktopActivity | None = None):
        self.store, self.executor = store, executor
        self.activity = activity
        self.core = AgentCore() if core is None else core
        self.ownership = ownership or ExecutionOwnership(store.shared.path)
        self._closed = False
        self._active_requests: set[str] = set()
        self._activity_lock = Lock()
        # Only the short durable-reservation -> native-submit interval is locked.
        # The executor releases it immediately after submit, before waiting.
        self._dispatch_lock = RLock()
        self.observations = ObservationCache()
        self.loop = AgentLoop(self, planner, reuse_detail=reuse_detail, activity=activity)
        if self.ownership.owned:
            try:
                self._restart_recovery()
            except Exception:
                self.ownership.close()
                raise

    def _require_owner(self):
        if self._closed:
            raise AgentError("AGENT_STOPPING", "Task execution is stopping.", 503)
        self.ownership.require()

    def _command(self, command_id, payload, operation, *, defer_history=False):
        with self._dispatch_lock:
            self._require_owner()
            detail, fresh = self.store.command(command_id, payload, operation)
            if fresh and payload["command"] in ("create", "resume", "authorize"):
                task = detail["task"]
                if automatic(task) and task["status"] not in TERMINAL and task["status"] != "PAUSED":
                    self.loop.wake(task)
            return detail if defer_history else materialize(detail)

    @staticmethod
    def _check_driver(task, expected_version):
        if automatic(task) != (expected_version is not None):
            raise AgentError("AUTO_TASK_MANAGED", "Only the task's selected driver may submit steps.", 403)
        if expected_version is not None and task["version"] != expected_version:
            raise AgentError("STALE_DECISION", "The task changed before this decision could be applied.")

    def _task(self, db, task_id):
        canonical_id(task_id)
        return self.store.read(db, "tasks", task_id)

    def _step(self, db, task, step_id=None):
        step_id = step_id or task["current_step_id"]
        if step_id is None:
            raise AgentError("STEP_REQUIRED", "Prepare an explicit bounded tool step first.")
        canonical_id(step_id)
        step = self.store.read(db, "task_steps", step_id)
        if step["task_id"] != task["task_id"] or task["current_step_id"] != step_id:
            raise AgentError("STEP_SCOPE_MISMATCH", "This step is not the task's current step.", 403)
        return step

    def get_task(self, task_id):
        detail = self.store.get_task(task_id)
        # A background tab may miss the deadline timer. Settle on refresh too.
        if automatic(detail["task"]) and any(
            grant["status"] in ("PENDING", "GRANTED") and expired(grant)
            for grant in detail["authorizations"]
        ):
            self._expire_authorizations(task_id)
            return self.store.get_task(task_id)
        return detail

    def loop_snapshot(self, task_id):
        """On a fresh wake, check active grants without unpacking all earlier actions."""
        canonical_id(task_id)
        with self.store.transaction() as db:
            detail = self.store.snapshot(db, task_id)
            if not automatic(detail["task"]) or not any(expired(a) for a in self.store.open_grants(db, task_id)):
                return detail
        self._expire_authorizations(task_id)
        with self.store.transaction() as db:
            return self.store.snapshot(db, task_id)

    def list_tasks(self, limit=50):
        return self.store.list_tasks(limit)

    def list_events(self, task_id, after_sequence=0, limit=100):
        return self.store.list_events(task_id, after_sequence, limit)

    def list_authorizations(self, task_id):
        self._expire_authorizations(task_id)
        with self.store.transaction() as db:
            self._task(db, task_id)
            return self.store.history_rows(db, "authorizations", task_id).unpack()

    def list_executions(self, task_id):
        self._expire_authorizations(task_id, automatic_only=True)
        with self.store.transaction() as db:
            self._task(db, task_id)
            return self.store.history_rows(db, "tool_executions", task_id).unpack()

    def get_tool_registry(self):
        return self.executor.registry.list_definitions()

    list_tools = get_tool_registry

    def create_task(self, command_id, goal, metadata=None, *, mode="manual", access="confirm",
                    planner_model: PlannerModel | None = None):
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 4096 or "\0" in goal or any(0xD800 <= ord(c) <= 0xDFFF for c in goal):
            raise AgentError("INVALID_REQUEST", "A nonempty goal of at most 4096 characters is required.", 422)
        metadata = {} if metadata is None else metadata
        if (mode not in ("manual", "auto") or access not in ("confirm", "full")
                or not isinstance(metadata, dict) or {"agent_mode", "agent_access", "planner_model"}.intersection(metadata)
                or (planner_model is not None and not isinstance(planner_model, PlannerModel))
                or (mode == "manual" and (access != "confirm" or planner_model is not None))):
            raise AgentError("INVALID_REQUEST", "Use dedicated automatic task options outside metadata.", 422)
        options = {}
        if mode == "auto":
            metadata = {**metadata, "agent_mode": "auto"}
            if access == "full":
                metadata["agent_access"] = options["access"] = access
            if planner_model is not None:
                metadata["planner_model"] = options["planner_model"] = planner_model.model_dump(mode="json")
        if len(encode(metadata)) > 8192:
            raise AgentError("INVALID_REQUEST", "Task metadata must be a bounded object.", 422)

        isolated = requires_isolation(goal)

        def operation(db):
            if planner_model is not None and not isolated:
                validator = getattr(self.loop.planner, "validate_selection", None)
                if not callable(validator):
                    raise AgentError("PLANNER_UNAVAILABLE", "Planning is unavailable.", 503)
                validator(planner_model, db)
            task = Task(task_id=str(uuid4()), goal=goal.strip(), created_at=timestamp(), updated_at=timestamp(), metadata=metadata).model_dump(mode="json")
            self.store.save(db, "tasks", task)
            self.store.emit(db, task, "task.created", {"status": "CREATED", **options}, command_id)
            if isolated:
                code = "DESKTOP_ISOLATION_UNAVAILABLE"
                task["error"] = {"code": code, "message": _ISOLATION_ERROR}
                self.store.transition(db, task, "PLANNING", command_id, "desktop_selection")
                self.store.emit(db, task, "agent.planning.failed", {"code": code}, command_id)
                self.store.transition(db, task, "FAILED", command_id, code)
            elif mode == "auto":
                self.store.transition(db, task, "PLANNING", command_id, "automatic_task")
            return self.store.snapshot(db, task["task_id"])
        return self._command(command_id, {"command": "create", "goal": goal, "metadata": metadata, **options}, operation)

    @staticmethod
    def _creation_options(db, task_id):
        # Legacy callers could put arbitrary access/model hints into metadata.
        # Only the runtime's immutable creation event records a dedicated option.
        row = db.execute("SELECT document FROM agent_events WHERE task_id=? AND sequence=1", (task_id,)).fetchone()
        event = json.loads(row[0]) if row else {}
        return event["data"] if event.get("type") == "task.created" else {}

    @staticmethod
    def _check_history_size(history):
        if detail_bytes(history) >= MAX_HISTORY_BYTES:
            raise AgentError("TASK_HISTORY_LIMIT", "The task history reached its size limit.")

    def begin_planning(self, task_id, version):
        command_id = str(uuid4())
        snapshot = {}
        def operation(db):
            task = self._task(db, task_id)
            self._check_driver(task, version)
            if task["status"] == "VERIFYING":
                self.store.transition(db, task, "PLANNING", command_id, "observation_available")
            if task["status"] != "PLANNING":
                raise AgentError("TASK_NOT_READY", "The task cannot request a decision.")
            if self._creation_options(db, task_id).get("planner_model") != task["metadata"].get("planner_model"):
                raise AgentError("PLANNER_UNAVAILABLE", "The planning selection does not match this task.", 409)
            snapshot.update(self.store.snapshot(db, task_id))
            self._check_history_size(snapshot)
            self.store.emit(db, task, "agent.planning.started", {"mode": "auto"}, command_id)
            return task
        # Keep the original task-only command receipt. Pass the exact history
        # checked in this transaction to the loop, after the commit succeeds.
        snapshot["task"] = self._command(command_id, {"command": "plan", "task_id": task_id}, operation)
        return snapshot

    def _save_proposal(self, db, task, step, risk, command_id):
        mode = "auto" if automatic(task) else "manual"
        full_access = (mode == "auto" and risk == "HIGH" and task["metadata"].get("agent_access") == "full"
                       and self._creation_options(db, task["task_id"]).get("access") == "full")
        authorization = make_authorization(step, risk, task_full_access=full_access)
        step["authorization_id"] = authorization["authorization_id"]
        task["current_step_id"] = step["step_id"]
        task["result"] = None
        self.store.save(db, "task_steps", step)
        self.store.save(db, "authorizations", authorization)
        self.store.emit(db, task, "agent.planning.completed", {"mode": mode, "step_id": step["step_id"], "tool_id": step["tool_id"]}, command_id)
        self.store.emit(db, task, "authorization.required", {"authorization_id": authorization["authorization_id"], "risk_level": risk}, command_id)
        if authorization["status"] == "GRANTED":
            policy = "task_full_access" if full_access else "read_only_single_use"
            self.store.emit(db, task, "authorization.granted", {"authorization_id": authorization["authorization_id"], "policy": policy}, command_id)
        else:
            self.store.transition(db, task, "AWAITING_CONFIRMATION", command_id)

    def prepare_step(self, command_id, task_id, tool_id, input, verification=None, *,
                     expected_version=None, continue_after_verify=False, field_plan=None,
                     observation_plan=None, planned_from=None):
        self._require_owner()
        if type(continue_after_verify) is not bool or (continue_after_verify and (
                expected_version is None or tool_id != SET_VALUE or verification is not None)):
            raise AgentError("TOOL_BLOCKED", "Only an automatic field replacement can continue.", 403)
        if tool_id in AUTO_READS and (expected_version is None or verification is not None):
            raise AgentError("TOOL_BLOCKED", "Only automatic planning can use document sources.", 403)
        if tool_id == OPEN_APP and (expected_version is None or verification is not None
                                    or field_plan is not None or observation_plan is not None):
            raise AgentError("TOOL_BLOCKED", "Only an explicit application goal can open an app.", 403)
        if isinstance(tool_id, str) and tool_id in EXTENSIONS and (
                verification is not None or field_plan is not None or observation_plan is not None):
            raise AgentError("TOOL_BLOCKED", "Extensions bind their own output checks.", 403)
        inputs = self.executor.validate(tool_id, input)
        condition = self.executor.normalize_verification(tool_id, inputs, verification)
        risk = self.executor.risk_level(tool_id)
        if risk == "BLOCKED":
            raise AgentError("TOOL_BLOCKED", "This tool is outside the authorized execution policy.", 403)
        if expected_version is not None and risk != "LOW" and condition is None:
            raise AgentError("VERIFICATION_REQUIRED", "Automatic actions require a readable condition.")
        def operation(db):
            task = self._task(db, task_id)
            self._check_driver(task, expected_version)
            if task["status"] not in ("CREATED", "PLANNING", "VERIFYING") or task["active_execution_id"] or task["active_verification_id"] or task["recovery_required"]:
                raise AgentError("TASK_NOT_READY", "The task cannot accept a new tool step in its current state.")
            detail = self.store.snapshot(db, task_id)
            self._check_history_size(detail)
            if (field_plan is not None or observation_plan is not None) and expected_version is None:
                raise AgentError("TOOL_BLOCKED", "Only the automatic planner can submit a checklist.", 403)
            if expected_version is not None:
                # Validate all observations again in the current transaction.
                # No prior authorization is evidence for a new proposal.
                if planned_from is not None and (task != planned_from["task"] or any(
                    detail[k].documents != planned_from[k].documents for k in ("steps", "executions", "authorizations")
                )):
                    raise AgentError("PLANNER_HISTORY_CHANGED", "Task history changed during planning.")
                if tool_id in EXTENSIONS:
                    if detail["steps"] or local_goal(task["goal"]) != (tool_id, inputs):
                        raise AgentError("TOOL_BLOCKED", "A matching standalone local goal is required.", 403)
                elif tool_id == OPEN_APP:
                    if detail["steps"] or resolve_open_goal(task["goal"]) != inputs["app_id"]:
                        raise AgentError("TOOL_BLOCKED", "The goal must name exactly one supported app.", 403)
                else:
                    check_plan(detail, tool_id, field_plan)
                    check_observation_plan(detail, tool_id, inputs.get("title"), observation_plan, field_plan)
                    projection = self.observations.project(detail) if type(self.loop.planner) is ModelPlanner else None
                    require_observed_inputs(detail, tool_id, inputs, continuing=continue_after_verify, observed=projection)
            if task["current_step_id"]:
                previous = self._step(db, task)
                if previous["status"] in ("PREPARED", "EXECUTING", "UNKNOWN") and not verified_checkpoint(previous):
                    raise AgentError("STEP_PENDING", "Resolve the current step before preparing another.")
            if task["status"] != "PLANNING":
                self.store.transition(db, task, "PLANNING", command_id, "explicit_user_step")
            mode = "auto" if automatic(task) else "manual"
            if mode == "manual":
                self.store.emit(db, task, "agent.planning.started", {"mode": mode}, command_id)
            step = TaskStep(step_id=str(uuid4()), task_id=task_id, tool_id=tool_id, input=inputs,
                            verification=condition, continue_after_verify=continue_after_verify, field_plan=field_plan,
                            observation_plan=observation_plan,
                            created_at=timestamp()).model_dump(mode="json")
            self._save_proposal(db, task, step, risk, command_id)
            return self.store.snapshot(db, task_id)
        payload = {"command": "prepare", "task_id": task_id, "tool_id": tool_id, "input": inputs, "verification": condition}
        if continue_after_verify:
            payload["continue_after_verify"] = True
        if field_plan is not None:
            if not isinstance(field_plan, list) or not all(isinstance(item, FieldIntent) for item in field_plan):
                raise mismatch()
            payload["field_plan"] = [item.model_dump() for item in field_plan]
        if observation_plan is not None:
            if not isinstance(observation_plan, ObservationPlan):
                raise mismatch()
            payload["observation_plan"] = observation_plan.model_dump()
        return self._command(command_id, payload, operation, defer_history=expected_version is not None)

    def _expire_authorizations(self, task_id, *, automatic_only=False):
        canonical_id(task_id)
        if not self.ownership.owned or self._closed:
            return
        events = []
        with self.store.transaction() as db:
            task = self._task(db, task_id)
            if automatic_only and not automatic(task):
                return
            grants = self.store.open_grants(db, task_id)
            for authorization in grants:
                if authorization["status"] in ("PENDING", "GRANTED") and expired(authorization):
                    authorization["status"] = "EXPIRED"
                    self.store.save(db, "authorizations", authorization)
                    event = self.store.emit(db, task, "authorization.expired", {"authorization_id": authorization["authorization_id"]})
                    events.append(event)
                    if automatic(task) and task["status"] in ("PLANNING", "PAUSED", "AWAITING_CONFIRMATION"):
                        task["error"] = {"code": "AUTHORIZATION_EXPIRED", "message": "The operation authorization expired."}
                        self.store.transition(db, task, "CANCELLED", reason="authorization_expired")
                        events.extend(json.loads(row[0]) for row in db.execute(
                            "SELECT document FROM agent_events WHERE task_id=? AND sequence>? ORDER BY sequence",
                            (task_id, event["sequence"])))
        self.store.notify(events)
        return task, grants

    def decide_authorization(self, command_id, task_id, authorization_id, decision):
        if decision not in ("grant", "deny"):
            raise AgentError("INVALID_REQUEST", "Authorization decision must be grant or deny.", 422)
        canonical_id(authorization_id)
        self._expire_authorizations(task_id)
        def operation(db):
            task = self._task(db, task_id)
            authorization = self.store.read(db, "authorizations", authorization_id)
            if authorization["task_id"] != task_id:
                raise AgentError("AUTHORIZATION_SCOPE_MISMATCH", "This authorization belongs to another task.", 403)
            if task["status"] in TERMINAL or task["status"] == "UNKNOWN" or task["recovery_required"] or (automatic(task) and task["status"] == "PAUSED"):
                raise AgentError("TASK_NOT_READY", "This task cannot accept an authorization decision.")
            if authorization["status"] != "PENDING":
                raise AgentError("AUTHORIZATION_NOT_PENDING", "This authorization is no longer pending.")
            if expired(authorization):
                raise AgentError("AUTHORIZATION_EXPIRED", "This authorization has expired.")
            authorization["status"] = "GRANTED" if decision == "grant" else "DENIED"
            authorization["decided_at"] = timestamp()
            authorization["granted_scope"] = authorization["requested_scope"] if decision == "grant" else None
            self.store.save(db, "authorizations", authorization)
            self.store.emit(db, task, "authorization.granted" if decision == "grant" else "authorization.denied", {"authorization_id": authorization_id, "decision": decision}, command_id)
            if automatic(task) and decision == "deny":
                self.store.transition(db, task, "CANCELLED", command_id, "authorization_denied")
            return self.store.snapshot(db, task_id)
        return self._command(command_id, {"command": "authorize", "task_id": task_id, "authorization_id": authorization_id, "decision": decision}, operation)

    @staticmethod
    def _precondition(detail, condition, *, before=None):
        """Bind an automatic action to the last complete pre-approval observation."""
        for execution in reversed(detail["executions"]):
            if before is not None:
                if execution["execution_id"] == before:
                    before = None
                continue
            if execution["tool_id"] in (SET_VALUE, INVOKE):
                break  # No pre-write observation can authorize a subsequent replacement.
            if execution["tool_id"] != CAPABILITIES or execution["status"] != "SUCCEEDED":
                continue
            state = execution["output"]
            if (any(state["window"][key] != condition["target"][key] for key in ("hwnd", "pid"))
                    or state["control"]["runtime_id"] != condition["control"]["runtime_id"]):
                continue
            prop = condition["property"]
            original = state["current_value" if prop == "value" else "is_enabled"]
            if state["is_password"] or (prop == "value" and state["value_truncated"]) or original is None:
                break
            baseline = {"control": condition["control"], "property": prop, "expected": original}
            if detail["steps"] and _has_plan(detail["steps"][0]):
                baseline["field_identity"] = {key: state["control"][key] for key in ("name", "automation_id")}
                if detail["steps"][0].get("observation_plan"):
                    baseline["field_identity"].update(window_title=state["window"]["title"],
                                                      control_type=state["control"]["control_type"])
            return baseline
        raise AgentError("PRECONDITION_UNAVAILABLE", "A complete observation is required before approval.")

    def _begin_input_check(self, snapshot, step_id):
        # Reuse the expiry check's short snapshot. Never wait with the dispatch lock,
        # a SQLite transaction or the single COM worker occupied.
        if self.activity is None or not snapshot:
            return None, None
        task, grants = snapshot
        if task["current_step_id"] == step_id and task["status"] in _DISPATCH_STATES and any(
            a["step_id"] == step_id and a["status"] == "GRANTED" and a["tool_id"] in _FOREGROUND
            for a in grants
        ):
            return task["version"], self.activity.begin()
        return None, None

    def _pause_input(self, db, task, command_id, reason):
        task["pause_requested"] = True
        task["error"] = {"code": reason, "message": PAUSE_REASONS[reason]}
        self.store.transition(db, task, "PAUSED", command_id, reason=reason)

    def pause_planning_for_input(self, task_id, version, reason):
        """Only the observed planning turn can yield; never interrupt a submitted action."""
        command_id = str(uuid4())

        def operation(db):
            task = self._task(db, task_id)
            self._check_driver(task, version)
            if task["status"] != "PLANNING" or task["active_execution_id"] or task["active_verification_id"]:
                raise AgentError("STALE_DECISION", "The planning turn has ended.")
            self._pause_input(db, task, command_id, reason)
            return task

        self._command(command_id, {"command": "yield_desktop", "task_id": task_id}, operation)

    def _check_launch(self, task_id, execution_id, grant):
        # Installation/signature checks run on the desktop worker and can be
        # slow. Re-check the reservation after them, next to CreateProcess.
        with self._dispatch_lock:
            if self._closed or not self.ownership.owned:
                raise DesktopError("AGENT_STOPPING", 409, "The Runtime is stopping.")
            with self.store.transaction() as db:
                task = self._task(db, task_id)
                if (task["status"] != "EXECUTING" or task["active_execution_id"] != execution_id
                        or task["pause_requested"] or task["cancel_requested"]):
                    raise DesktopError("APP_OPEN_CANCELLED", 409, "This launch is no longer active.")
                current = self.store.read(db, "authorizations", grant["authorization_id"])
                if expired(grant) or expired(current):
                    raise DesktopError("AUTHORIZATION_EXPIRED", 409, "The launch authorization expired.")
                if current != grant:
                    raise DesktopError("AUTHORIZATION_SCOPE_MISMATCH", 403, "The launch authorization changed.")

    def execute_step(self, command_id, task_id, step_id, *, expected_version=None, turn_input=None):
        self._require_owner()
        canonical_id(step_id)
        checked_version, input_stamp = self._begin_input_check(self._expire_authorizations(task_id), step_id)
        dispatch_options = {}
        def reserve(db):
            task = self._task(db, task_id)
            self._check_driver(task, expected_version)
            if task["status"] not in _DISPATCH_STATES or task["active_execution_id"] or task["recovery_required"] or task["pause_requested"] or task["cancel_requested"]:
                raise AgentError("TASK_NOT_READY", "The task cannot start a tool in its current state.")
            step = self._step(db, task, step_id)
            if step["status"] != "PREPARED":
                raise AgentError("STEP_ALREADY_EXECUTED", "This step was already submitted; it cannot be replayed.")
            # Revalidate the exact persisted arguments and grant immediately before submit.
            self.executor.validate(step["tool_id"], step["input"])
            authorization = self.store.read(db, "authorizations", step["authorization_id"])
            validate_grant(authorization, step)
            if step["tool_id"] in EXTENSIONS:
                if (authorization["risk_level"] != self.executor.risk_level(step["tool_id"])
                        or step["verification"] != self.executor.normalize_verification(step["tool_id"], step["input"])
                        or automatic(task) and local_goal(task["goal"]) != (step["tool_id"], step["input"])):
                    raise AgentError("TOOL_BLOCKED", "The local tool or its scope has changed.", 403)
                dispatch_options["task_id"] = task_id
            if requires_isolation(task["goal"]):
                raise AgentError("DESKTOP_ISOLATION_UNAVAILABLE", _ISOLATION_ERROR, 409)
            if step["tool_id"] == OPEN_APP and (
                not automatic(task) or resolve_open_goal(task["goal"]) != step["input"]["app_id"]
            ):
                raise AgentError("TOOL_BLOCKED", "The authorized application no longer matches the goal.", 403)
            if self.activity is not None and step["tool_id"] in _FOREGROUND:
                if checked_version != task["version"]:
                    raise AgentError("STALE_DECISION", "The task changed before desktop admission.")
                reason = self.activity.check(input_stamp)
                if not reason and turn_input is not None:
                    reason = turn_input.changed(input_stamp)
                if reason:
                    self._pause_input(db, task, command_id, reason)
                    return self.store.snapshot(db, task_id)
                dispatch_options["input_stamp"] = input_stamp
            if automatic(task) and step["verification"] is not None and step["tool_id"] in (SET_VALUE, INVOKE):
                prior = {"steps": self.store.history_rows(db, "task_steps", task_id),
                         "executions": self.store.history_rows(db, "tool_executions", task_id)}
                dispatch_options["precondition"] = self._precondition(prior, step["verification"])
            authorization["status"] = "CONSUMED"
            self.store.save(db, "authorizations", authorization)
            execution_id = str(uuid4())
            execution = ToolExecution(execution_id=execution_id, task_id=task_id, step_id=step_id, tool_id=step["tool_id"], request_id=execution_id, status="RUNNING", started_at=timestamp(), work_may_continue=True).model_dump(mode="json")
            step["status"], step["execution_id"] = "EXECUTING", execution["execution_id"]
            task["active_execution_id"] = execution["execution_id"]
            if task["status"] != "EXECUTING":
                self.store.transition(db, task, "EXECUTING", command_id)
            self.store.save(db, "task_steps", step)
            self.store.save(db, "tool_executions", execution)
            self.store.emit(db, task, "tool.execution.started", {"execution_id": execution["execution_id"], "step_id": step_id, "tool_id": step["tool_id"]}, command_id)
            return self.store.snapshot(db, task_id)
        self._dispatch_lock.acquire()
        dispatch_locked = True
        def release_dispatch():
            nonlocal dispatch_locked
            if dispatch_locked:
                dispatch_locked = False
                self._dispatch_lock.release()
        try:
            self._require_owner()
            try:
                detail, fresh = self.store.command(command_id, {"command": "execute", "task_id": task_id, "step_id": step_id}, reserve)
            except AgentError as error:
                if error.code == "AUTHORIZATION_EXPIRED":
                    # The deadline can pass during the click buffer. Persist expiry
                    # outside the rejected reservation before returning to the driver.
                    self._expire_authorizations(task_id)
                    if expected_version is not None:
                        raise AgentError("STALE_DECISION", "Authorization expired during admission.") from None
                raise
            if not fresh:
                return detail
            if detail["task"]["status"] == "PAUSED":
                return detail if expected_version is not None else materialize(detail)
            step = next(item for item in reversed(detail["steps"]) if item["step_id"] == step_id)
            execution = next(item for item in reversed(detail["executions"]) if item["execution_id"] == step["execution_id"])
            request_id = execution["request_id"]
            with self._activity_lock:
                self._active_requests.add(request_id)
            try:
                grant = next(item for item in reversed(detail["authorizations"]) if item["authorization_id"] == step["authorization_id"])
                if expired(grant):
                    outcome = {"status": "FAILED", "executed": False, "verification_status": "FAILED", "error": {"code": "AUTHORIZATION_EXPIRED", "message": "The single-operation grant expired before native admission."}, "work_may_continue": False}
                else:
                    if step["tool_id"] == OPEN_APP or step["tool_id"] in EXTENSIONS:
                        dispatch_options["launch_guard"] = lambda: self._check_launch(task_id, request_id, grant)
                    outcome = self.executor.execute(step["tool_id"], step["input"], request_id,
                                                    on_submitted=release_dispatch, **dispatch_options)
            except Exception:
                outcome = {"status": "UNKNOWN", "executed": None, "verification_status": "UNKNOWN", "error": {"code": "EXECUTOR_OUTCOME_UNKNOWN", "message": "The executor outcome is uncertain; do not replay the operation."}, "work_may_continue": True}
        finally:
            release_dispatch()
        with self._settling(request_id, outcome):
            result = self._finish_execution(task_id, execution["execution_id"], outcome, command_id)
        if outcome.get("work_may_continue"):
            registered = self.executor.on_late_result(request_id, lambda value: self._late_result(task_id, execution["execution_id"], request_id, value))
            if not registered:
                self._release_request(request_id)
        return result if expected_version is not None else materialize(result)

    def _finish_execution(self, task_id, execution_id, outcome, command_id=None, *, late=False):
        if len(encode(outcome)) > MAX_EXECUTION_RESULT_BYTES:
            outcome = {"status": "UNKNOWN", "executed": outcome.get("executed"), "output": None, "verification_status": "UNKNOWN", "evidence": None, "error": {"code": "EXECUTION_RESULT_TOO_LARGE", "message": "The tool response exceeded the bounded task result budget; read a smaller scope before taking further action."}, "work_may_continue": bool(outcome.get("work_may_continue"))}
        events = []
        with self.store.transaction() as db:
            previous_event = db.execute("SELECT COALESCE(MAX(rowid),0) FROM agent_events").fetchone()[0]
            task = self._task(db, task_id)
            execution = self.store.read(db, "tool_executions", execution_id)
            step = self.store.read(db, "task_steps", execution["step_id"])
            if (outcome.get("error") or {}).get("code") == "AUTHORIZATION_EXPIRED":
                authorization = self.store.read(db, "authorizations", step["authorization_id"])
                authorization["status"] = "EXPIRED"
                self.store.save(db, "authorizations", authorization)
                self.store.emit(db, task, "authorization.expired", {"authorization_id": authorization["authorization_id"]}, command_id)
            for key in ("status", "executed", "output", "verification_status", "evidence", "error", "work_may_continue"):
                if key in outcome:
                    execution[key] = outcome[key]
            execution["completed_at"] = timestamp()
            if execution["status"] not in ("SUCCEEDED", "FAILED", "UNKNOWN"):
                execution["status"] = "UNKNOWN"
            step["status"] = execution["status"]
            # Provider uncertainty can outlive a completed COM call. Only an
            # actually outstanding worker Future occupies the local execution slot.
            continuing = bool(execution["work_may_continue"]) and self.executor.is_active(execution["request_id"])
            current = task["active_execution_id"] == execution_id and task["current_step_id"] == step["step_id"]
            if not continuing and current:
                task["active_execution_id"] = None
            self.store.save(db, "tool_executions", execution)
            self.store.save(db, "task_steps", step)
            event_type = {"SUCCEEDED": "completed", "FAILED": "failed", "UNKNOWN": "unknown"}[execution["status"]]
            self.store.emit(db, task, f"tool.execution.{event_type}", {"execution_id": execution_id, "status": execution["status"], "verification_status": execution["verification_status"], "late": late}, command_id)
            launch_rejected = (current and step["tool_id"] == OPEN_APP and execution["status"] == "FAILED"
                               and execution["executed"] is False and not execution["work_may_continue"])
            code = (execution["error"] or {}).get("code")
            if launch_rejected and task["cancel_requested"] and task["status"] == "UNKNOWN":
                task["recovery_required"] = False
                self.store.transition(db, task, "CANCELLED", command_id, "launch_not_submitted")
            elif not late and task["status"] == "EXECUTING":
                target = "VERIFYING" if execution["status"] == "SUCCEEDED" else execution["status"]
                if launch_rejected and code in ("DESKTOP_INPUT_CHANGED", "DESKTOP_INPUT_UNAVAILABLE"):
                    target = "PAUSED"
                    reason = "DESKTOP_IN_USE" if code == "DESKTOP_INPUT_CHANGED" else code
                    task["pause_requested"] = True
                    task["error"] = {"code": reason, "message": PAUSE_REASONS[reason]}
                elif task["pause_requested"] and step["tool_id"] == OPEN_APP and (
                    target == "VERIFYING" or (launch_rejected and code == "APP_OPEN_CANCELLED")
                ):
                    target = "PAUSED"
                if target == "UNKNOWN":
                    task["recovery_required"] = True
                if target == "FAILED":
                    task["error"] = execution["error"] or {"code": "TOOL_FAILED", "message": "The tool reported definite failure."}
                self.store.transition(db, task, target, command_id)
            result = self.store.snapshot(db, task_id)
            if command_id:
                self.store.settle(db, command_id, result)
            events = [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE rowid>? ORDER BY rowid", (previous_event,))]
        self.store.notify(events)
        return result

    def _late_result(self, task_id, execution_id, request_id, outcome):
        try:
            self._finish_execution(task_id, execution_id, outcome, late=True)
        finally:
            with self._activity_lock:
                self._active_requests.discard(request_id)

    def _renew_launch(self, db, task, step, command_id):
        # A consumed grant is never restored. Only an explicit resume after
        # a definite pre-launch veto may propose a new attempt.
        attempt = self.store.read(db, "tool_executions", step["execution_id"])
        if (not automatic(task) or attempt["step_id"] != step["step_id"] or attempt["status"] != "FAILED"
                or attempt["executed"] is not False or attempt["work_may_continue"]
                or (attempt["error"] or {}).get("code") not in (
                    "APP_OPEN_CANCELLED", "DESKTOP_INPUT_CHANGED", "DESKTOP_INPUT_UNAVAILABLE")
                or requires_isolation(task["goal"]) or resolve_open_goal(task["goal"]) != step["input"]["app_id"]):
            raise AgentError("RECOVERY_REQUIRED", "Cannot establish that the previous launch was blocked.")
        self._check_history_size(self.store.snapshot(db, task["task_id"]))
        inputs = self.executor.validate(OPEN_APP, step["input"])
        condition = self.executor.normalize_verification(OPEN_APP, inputs, None)
        new_step = TaskStep(step_id=str(uuid4()), task_id=task["task_id"], tool_id=OPEN_APP, input=inputs,
                            verification=condition, created_at=timestamp()).model_dump(mode="json")
        self._save_proposal(db, task, new_step, self.executor.risk_level(OPEN_APP), command_id)

    def _control(self, command_id, task_id, action):
        def operation(db):
            task = self._task(db, task_id)
            auto = automatic(task)
            executing, verifying = bool(task["active_execution_id"]), bool(task["active_verification_id"])
            step, granted, reading, opening = None, False, False, False
            if (action == "resume" and task["status"] == "PAUSED" and task["current_step_id"]
                    and not (task["recovery_required"] or executing or verifying)):
                step = self._step(db, task)
                if step["status"] == "PREPARED":
                    grant = self.store.read(db, "authorizations", step["authorization_id"])
                    granted = grant["status"] == "GRANTED"
            elif action != "resume" and executing and auto:
                tool_id = self._step(db, task)["tool_id"]
                reading = tool_id in (LIST, INSPECT, CAPABILITIES, *AUTO_READS)
                opening = tool_id == OPEN_APP
            target = self.core.control(
                action=action, status=task["status"], auto=auto, recovery_required=task["recovery_required"],
                executing=executing, verifying=verifying, reading=reading, step=step and step["status"],
                granted=granted, verified=(task["result"] or {}).get("verification_status") == "VERIFIED",
            )
            if target == "TASK_TERMINAL":
                raise AgentError("TASK_TERMINAL", "A terminal task cannot be controlled.")
            if opening and action == "pause" and task["status"] == "EXECUTING" and target == "UNKNOWN":
                # The worker checks pause_requested before CreateProcess. Wait
                # for proof of rejection, success or an uncertain outcome.
                target = "DEFER_PAUSE"
            if target == "RECOVERY_REQUIRED":
                if action == "resume":
                    raise AgentError("RECOVERY_REQUIRED", "Only a safely paused task can resume; uncertain operations require recovery.")
                raise AgentError("RECOVERY_REQUIRED", "UNKNOWN requires a new read-only recovery check.")
            if action in ("resume", "cancel") and (task["error"] or {}).get("code") in PAUSE_REASONS:
                task["error"] = None
            if action == "resume":
                if (auto and step and step["status"] == "SUCCEEDED"
                        and step["tool_id"] in (LIST, INSPECT, CAPABILITIES, READ_TEXT)):
                    # Preserve the evidence trail, but rediscover the targets after human intervention.
                    step["view_expired"] = True
                    self.store.save(db, "task_steps", step)
                task["pause_requested"] = False
                self.store.transition(db, task, target, command_id)
                if step and step["tool_id"] == OPEN_APP and step["status"] == "FAILED":
                    self._renew_launch(db, task, step, command_id)
                self.store.emit(db, task, "task.resumed", {"status": task["status"]}, command_id)
            else:
                task["pause_requested" if action == "pause" else "cancel_requested"] = True
                if target == "DEFER_PAUSE":
                    # Let the in-flight operation settle before publishing the pause.
                    self.store.emit(db, task, "task.pause.requested", {"status": task["status"]}, command_id)
                elif target == "UNKNOWN":
                    task["recovery_required"] = True
                    if task["status"] != "UNKNOWN":
                        self.store.transition(db, task, "UNKNOWN", command_id, f"{action}_requested_native_may_continue")
                    else:
                        self.store.emit(db, task, "task.status.changed", {"status": "UNKNOWN", "control_requested": action}, command_id)
                else:
                    if target == "CANCELLED":
                        task["recovery_required"] = False
                    self.store.transition(db, task, target, command_id)
                if action == "cancel":
                    for authorization in self.store.open_grants(db, task_id):
                        if authorization["status"] in ("PENDING", "GRANTED"):
                            authorization["status"] = "REVOKED"
                            self.store.save(db, "authorizations", authorization)
            return self.store.snapshot(db, task_id)
        return self._command(command_id, {"command": action, "task_id": task_id}, operation)

    def pause_task(self, command_id, task_id):
        return self._control(command_id, task_id, "pause")

    def resume_task(self, command_id, task_id):
        return self._control(command_id, task_id, "resume")

    def cancel_task(self, command_id, task_id):
        return self._control(command_id, task_id, "cancel")

    def verify_task(self, command_id, task_id, *, expected_version=None):
        return self._verify(command_id, task_id, recovering=False, expected_version=expected_version)

    def recover_task(self, command_id, task_id):
        return self._verify(command_id, task_id, recovering=True)

    def _read_condition(self, step, detail, request_id, release, *, write_attempt=None):
        if write_attempt is not None:
            # A user might have entered the expected value while a rejected write
            # was paused. A matching read cannot overturn a definite failure.
            if step["status"] not in ("SUCCEEDED", "UNKNOWN") or write_attempt["status"] != step["status"]:
                return {"verification_status": "FAILED", "error": write_attempt["error"] or {
                    "code": "TOOL_FAILED", "message": "The field replacement did not succeed."}}
        options = {}
        if step["tool_id"] in (COMPARE, QUOTE_TEXT, OPEN_APP) or step["tool_id"] in EXTENSIONS:
            options["baseline"] = next((item["output"] for item in detail["executions"]
                                        if item["execution_id"] == step["execution_id"]
                                        and item["status"] == "SUCCEEDED" and not item["work_may_continue"]), None)
        try:
            if step["tool_id"] == SET_VALUE and _has_plan(detail["steps"][0]):
                # A reused Runtime ID and an equal value alone cannot establish the field's identity.
                options["baseline"] = self._precondition(
                    detail, step["verification"], before=step["execution_id"])["field_identity"]
            outcome = self.executor.verify(step, request_id, on_submitted=release, **options)
        except Exception:
            return {"verification_status": "UNKNOWN", "error": {"code": "VERIFICATION_UNAVAILABLE",
                    "message": "Fresh verification could not be completed."}}
        evidence = outcome.get("evidence")
        if outcome.get("verification_status") == "VERIFIED" and (
            not isinstance(evidence, dict) or evidence.get("fresh") is not True or outcome.get("work_may_continue")
            or (write_attempt is not None and (write_attempt["work_may_continue"] or not matches_value(step, evidence)))
        ):
            return {**outcome, "verification_status": "UNKNOWN", "error": {"code": "VERIFICATION_EVIDENCE_REQUIRED",
                    "message": "Task completion requires fresh independent readback evidence."}}
        return outcome

    def _verify(self, command_id, task_id, *, recovering, expected_version=None):
        self._require_owner()
        def begin(db):
            task = self._task(db, task_id)
            if not recovering:
                self._check_driver(task, expected_version)
            if task["status"] != ("UNKNOWN" if recovering else "VERIFYING"):
                raise AgentError("TASK_NOT_READY", "The task is not ready for this verification command.")
            if task["active_execution_id"]:
                raise AgentError("EXECUTION_IN_PROGRESS", "The native operation may still be running; verification cannot settle it yet.")
            step = self._step(db, task)
            if step["verification"] is None:
                raise AgentError("VERIFICATION_REQUIRED", "The task needs an explicit readable final acceptance condition.")
            if step["execution_id"] is None:
                raise AgentError("NO_EXECUTION_EVIDENCE", "No submitted tool execution exists for this step.")
            if recovering:
                self.store.transition(db, task, "VERIFYING", command_id, "explicit_read_only_recovery")
            # Reserve this verification with a durable token; another command cannot verify concurrently.
            marker = str(uuid4())
            task["active_verification_id"] = marker
            self.store.emit(db, task, "verification.started", {"step_id": step["step_id"], "recovery": recovering}, command_id)
            return self.store.snapshot(db, task_id)
        # Prevent concurrent verify commands even though VERIFYING is itself the stable state.
        def guarded_begin(db):
            task = self._task(db, task_id)
            if task["active_verification_id"]:
                raise AgentError("VERIFICATION_IN_PROGRESS", "Another final verification is running.")
            return begin(db)
        self._dispatch_lock.acquire()
        dispatch_locked = True
        def release_dispatch():
            nonlocal dispatch_locked
            if dispatch_locked:
                dispatch_locked = False
                self._dispatch_lock.release()
        try:
            self._require_owner()
            detail, fresh = self.store.command(command_id, {"command": "recover" if recovering else "verify", "task_id": task_id}, guarded_begin)
            if not fresh:
                return detail
            step = next(item for item in reversed(detail["steps"]) if item["step_id"] == detail["task"]["current_step_id"])
            continuing = step["continue_after_verify"]
            prior = []
            if not continuing:
                detail["steps"] = detail["steps"].unpack()
                prior = [s for s in detail["steps"][:-1] if s["continue_after_verify"]]
            attempts = {}
            if prior:
                # Each linked field searches back to its own pre-write observation.
                # Decode the common execution history once for this verification.
                detail["executions"] = detail["executions"].unpack()
                attempts = {e["execution_id"]: e for e in detail["executions"]}
            elif continuing or (step["tool_id"] == SET_VALUE and _has_plan(detail["steps"][0])):
                attempt = next((e for e in reversed(detail["executions"])
                                if e["execution_id"] == step["execution_id"]), None)
                if attempt is not None:
                    attempts[step["execution_id"]] = attempt
            checks = []
            # Check the newest write first. Before completion also check for linked fields
            # that were changed by later writes. Each native read has its own timeout/ID.
            for candidate in [step, *prior]:
                if checks:
                    self._dispatch_lock.acquire()
                    dispatch_locked = True
                    with self.store.transaction() as db:
                        current = self._task(db, task_id)
                    if self._closed or current["status"] != "VERIFYING" or current["pause_requested"]:
                        break
                    self._release_request(request_id)
                subject = candidate
                request_id = str(uuid4())
                with self._activity_lock:
                    self._active_requests.add(request_id)
                outcome = self._read_condition(subject, detail, request_id, release_dispatch,
                                               write_attempt=attempts.get(subject["execution_id"]))
                release_dispatch()
                if outcome.get("verification_status") != "VERIFIED":
                    break
                checks.append({"step_id": subject["step_id"], "evidence": outcome["evidence"]})
        finally:
            release_dispatch()
        with self._settling(request_id, outcome), self.store.transaction() as db:
            previous_event = db.execute("SELECT COALESCE(MAX(rowid),0) FROM agent_events").fetchone()[0]
            task = self._task(db, task_id)
            task["active_verification_id"] = None
            state = outcome.get("verification_status", "UNKNOWN")
            if state not in ("VERIFIED", "FAILED", "UNKNOWN"):
                state = "UNKNOWN"
            interrupted = bool(prior) and state == "VERIFIED" and (task["pause_requested"] or task["cancel_requested"])
            if state == "VERIFIED" and prior and len(checks) != len(prior) + 1 and not interrupted:
                state = "UNKNOWN"
                outcome = {"error": {"code": "VERIFICATION_UNAVAILABLE", "message": "Field verification was interrupted."}}
            if task["status"] == "VERIFYING":
                # The reservation already committed. A broken engine must not strand
                # it, overrule negative evidence, or turn a partial pass into success.
                flags = dict(continuing=continuing, recovering=recovering,
                             pause=task["pause_requested"], cancel=task["cancel_requested"])
                try:
                    target = self.core.verification_target(state, **flags)
                    if target != AgentCore.verification_target(state, **flags):
                        raise AgentError("AGENT_CORE_INVALID", "Inconsistent verification decision.")
                except Exception:
                    if state != "FAILED":
                        state = "UNKNOWN"
                        interrupted = False
                        outcome = {**outcome, "error": {"code": "AGENT_CORE_INVALID",
                                   "message": "The verification decision could not be confirmed."}}
                    target = state
            if interrupted:
                # Only the current field can be recorded as verified. Resume must
                # start the entire final pass again, without replaying a write.
                self.store.emit(db, task, "verification.interrupted", {"step_id": step["step_id"]}, command_id)
            else:
                event = {"VERIFIED": "verification.completed", "FAILED": "verification.failed"}.get(state, "verification.unknown")
                self.store.emit(db, task, event, {"step_id": (step if state == "VERIFIED" else subject)["step_id"],
                                                 "verification_status": state}, command_id)
            if task["status"] == "VERIFYING":
                mode = "auto_step_condition" if automatic(task) else "manual_step_condition"
                if step["tool_id"] == COMPARE:
                    mode = "auto_value_comparison"
                elif step["tool_id"] == QUOTE_TEXT:
                    mode = "auto_text_answer"
                if prior and not interrupted:
                    mode = "auto_value_sequence"
                condition = step["verification"] if state == "VERIFIED" else subject["verification"]
                evidence = checks[0]["evidence"] if state == "VERIFIED" else outcome.get("evidence")
                task["result"] = {"verification_status": state, "evidence": evidence, "acceptance_condition": condition, "mode": mode}
                task["recovery_required"] = state == "UNKNOWN"
                if state == "VERIFIED":
                    if continuing:
                        step["verified_evidence"] = evidence
                        self.store.save(db, "task_steps", step)
                    elif prior and target == "COMPLETED":
                        task["result"]["checks"] = [*checks[1:], checks[0]]
                    if target == "COMPLETED" and step["tool_id"] == QUOTE_TEXT:
                        task["result"]["answer"] = step["input"]["answer"]
                task["error"] = outcome.get("error") if target in ("FAILED", "UNKNOWN") else None
                self.store.transition(db, task, target, command_id)
            result = self.store.snapshot(db, task_id)
            self.store.settle(db, command_id, result)
            events = [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE rowid>? ORDER BY rowid", (previous_event,))]
        self.store.notify(events)
        if outcome.get("work_may_continue"):
            version = result["task"]["version"]
            if not self.executor.on_late_result(request_id, lambda value: self._late_verification(task_id, request_id, version, value)):
                self._release_request(request_id)
        return result if expected_version is not None else materialize(result)

    @contextmanager
    def _settling(self, request_id, outcome):
        try:
            yield
        finally:
            # A failed database commit does not restart a finished native call.
            # Pending calls retain ownership until a late result or process exit.
            if not outcome.get("work_may_continue"):
                self._release_request(request_id)

    def _release_request(self, request_id):
        with self._activity_lock:
            self._active_requests.discard(request_id)

    def _late_verification(self, task_id, request_id, version, outcome):
        try:
            with self.store.transaction() as db:
                task = self._task(db, task_id)
                # A newer recovery or decision owns the task. Even emitting an event
                # here would invalidate its version and strand a subsequent plan.
                if task["version"] != version or task["status"] != "UNKNOWN":
                    return
                state = outcome.get("verification_status", "UNKNOWN")
                task["result"] = task["result"] or {}
                task["result"]["late_verification"] = {"request_id": request_id, "verification_status": state, "evidence": outcome.get("evidence"), "error": outcome.get("error")}
                event = self.store.emit(db, task, {"VERIFIED": "verification.completed", "FAILED": "verification.failed"}.get(state, "verification.unknown"), {"request_id": request_id, "verification_status": state, "late": True, "settles_task": False})
            self.store.notify([event])
        finally:
            self._release_request(request_id)

    def _restart_recovery(self):
        events = []
        with self.store.transaction() as db:
            previous_event = db.execute("SELECT COALESCE(MAX(rowid),0) FROM agent_events").fetchone()[0]
            tasks = [json.loads(row[0]) for row in db.execute("SELECT document FROM tasks WHERE status NOT IN ('COMPLETED','FAILED','CANCELLED')")]
            for task in tasks:
                task["active_execution_id"] = None
                task["recovery_required"] = True
                task["active_verification_id"] = None
                for execution in self.store.records(db, "tool_executions", task["task_id"]):
                    if execution["status"] in ("PENDING", "RUNNING") or execution["work_may_continue"]:
                        execution.update(status="UNKNOWN", verification_status="UNKNOWN", executed=None, work_may_continue=False, completed_at=timestamp(), error={"code": "RUNTIME_RESTARTED", "message": "The previous Runtime stopped before its native outcome was confirmed; no operation was replayed."})
                        self.store.save(db, "tool_executions", execution)
                        step = self.store.read(db, "task_steps", execution["step_id"])
                        step["status"] = "UNKNOWN"
                        self.store.save(db, "task_steps", step)
                        events.append(self.store.emit(db, task, "tool.execution.unknown", {"execution_id": execution["execution_id"], "reason": "runtime_restart"}))
                for authorization in self.store.records(db, "authorizations", task["task_id"]):
                    if authorization["status"] in ("PENDING", "GRANTED"):
                        authorization["status"] = "REVOKED"
                        self.store.save(db, "authorizations", authorization)
                if task["status"] != "UNKNOWN":
                    self.store.transition(db, task, "UNKNOWN", reason="runtime_restart_requires_read_only_recovery")
                else:
                    events.append(self.store.emit(db, task, "task.unknown", {"reason": "runtime_restart_requires_read_only_recovery"}))
            events = [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE rowid>? ORDER BY rowid", (previous_event,))]
        self.store.notify(events)

    def close(self):
        with self._dispatch_lock:
            self._closed = True
            self.loop.close()
            if hasattr(self.executor, "extensions"):
                self.executor.extensions.close()
            self.observations.clear()
            with self._activity_lock:
                active = bool(self._active_requests)
            if not active:
                self.ownership.close()
        # Active daemon native calls retain ownership until process exit; no pretend cancellation.
