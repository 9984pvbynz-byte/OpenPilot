"""Bounded manual task execution with durable grants, evidence and recovery."""

import json
from threading import Lock, RLock
from uuid import uuid4

from .authorization import expired, make_authorization, validate_grant
from .contracts import AgentError, Task, TaskStep, ToolExecution, canonical_id, timestamp
from .ownership import ExecutionOwnership
from .state_machine import TERMINAL
from .storage import AgentStore, encode

MAX_TASK_STEPS = 8
MAX_HISTORY_BYTES = 1_048_576
MAX_EXECUTION_RESULT_BYTES = 1_048_576


class ExecutionController:
    def __init__(self, store: AgentStore, executor, ownership: ExecutionOwnership | None = None):
        self.store, self.executor = store, executor
        self.ownership = ownership or ExecutionOwnership(store.shared.path)
        self._closed = False
        self._active_requests: set[str] = set()
        self._activity_lock = Lock()
        # Only the short durable-reservation -> native-submit interval is locked.
        # The executor releases it immediately after submit, before waiting.
        self._dispatch_lock = RLock()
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

    def _command(self, command_id, payload, operation):
        with self._dispatch_lock:
            self._require_owner()
            return self.store.command(command_id, payload, operation)[0]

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
        return self.store.get_task(task_id)

    def list_tasks(self, limit=50):
        return self.store.list_tasks(limit)

    def list_events(self, task_id, after_sequence=0, limit=100):
        return self.store.list_events(task_id, after_sequence, limit)

    def list_authorizations(self, task_id):
        self._expire_authorizations(task_id)
        return self.get_task(task_id)["authorizations"]

    def list_executions(self, task_id):
        return self.get_task(task_id)["executions"]

    def get_tool_registry(self):
        return self.executor.registry.list_definitions()

    list_tools = get_tool_registry

    def create_task(self, command_id, goal, metadata=None):
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 4096 or "\0" in goal or any(0xD800 <= ord(c) <= 0xDFFF for c in goal):
            raise AgentError("INVALID_REQUEST", "A nonempty goal of at most 4096 characters is required.", 422)
        metadata = {} if metadata is None else metadata
        if not isinstance(metadata, dict) or len(encode(metadata)) > 8192:
            raise AgentError("INVALID_REQUEST", "Task metadata must be a bounded object.", 422)
        def operation(db):
            task = Task(task_id=str(uuid4()), goal=goal.strip(), created_at=timestamp(), updated_at=timestamp(), metadata=metadata).model_dump(mode="json")
            self.store.save(db, "tasks", task)
            self.store.emit(db, task, "task.created", {"status": "CREATED"}, command_id)
            return self.store.detail(db, task["task_id"])
        return self._command(command_id, {"command": "create", "goal": goal, "metadata": metadata}, operation)

    def prepare_step(self, command_id, task_id, tool_id, input, verification=None):
        self._require_owner()
        inputs = self.executor.validate(tool_id, input)
        condition = self.executor.normalize_verification(tool_id, inputs, verification)
        risk = self.executor.risk_level(tool_id)
        if risk == "BLOCKED":
            raise AgentError("TOOL_BLOCKED", "This tool is outside the authorized execution policy.", 403)
        def operation(db):
            task = self._task(db, task_id)
            if task["status"] not in ("CREATED", "PLANNING", "VERIFYING") or task["active_execution_id"] or task["active_verification_id"] or task["recovery_required"]:
                raise AgentError("TASK_NOT_READY", "The task cannot accept a new tool step in its current state.")
            history = self.store.detail(db, task_id)
            if len(history["steps"]) >= MAX_TASK_STEPS or len(encode(history)) >= MAX_HISTORY_BYTES:
                raise AgentError("TASK_HISTORY_LIMIT", "This bounded task reached its step or history budget; create a new explicit task.")
            if task["current_step_id"]:
                previous = self._step(db, task)
                if previous["status"] in ("PREPARED", "EXECUTING", "UNKNOWN"):
                    raise AgentError("STEP_PENDING", "Resolve the current step before preparing another.")
            if task["status"] != "PLANNING":
                self.store.transition(db, task, "PLANNING", command_id, "explicit_user_step")
            self.store.emit(db, task, "agent.planning.started", {"mode": "manual"}, command_id)
            step = TaskStep(step_id=str(uuid4()), task_id=task_id, tool_id=tool_id, input=inputs, verification=condition, created_at=timestamp()).model_dump(mode="json")
            authorization = make_authorization(step, risk)
            step["authorization_id"] = authorization["authorization_id"]
            task["current_step_id"] = step["step_id"]
            task["result"] = None
            self.store.save(db, "task_steps", step)
            self.store.save(db, "authorizations", authorization)
            self.store.emit(db, task, "agent.planning.completed", {"mode": "manual", "step_id": step["step_id"], "tool_id": tool_id}, command_id)
            self.store.emit(db, task, "authorization.required", {"authorization_id": authorization["authorization_id"], "risk_level": risk}, command_id)
            if authorization["status"] == "GRANTED":
                self.store.emit(db, task, "authorization.granted", {"authorization_id": authorization["authorization_id"], "policy": "read_only_single_use"}, command_id)
            else:
                self.store.transition(db, task, "AWAITING_CONFIRMATION", command_id)
            return self.store.detail(db, task_id)
        return self._command(command_id, {"command": "prepare", "task_id": task_id, "tool_id": tool_id, "input": inputs, "verification": condition}, operation)

    def _expire_authorizations(self, task_id):
        canonical_id(task_id)
        if not self.ownership.owned or self._closed:
            return
        events = []
        with self.store.transaction() as db:
            task = self._task(db, task_id)
            for authorization in self.store.records(db, "authorizations", task_id):
                if authorization["status"] in ("PENDING", "GRANTED") and expired(authorization):
                    authorization["status"] = "EXPIRED"
                    self.store.save(db, "authorizations", authorization)
                    events.append(self.store.emit(db, task, "authorization.expired", {"authorization_id": authorization["authorization_id"]}))
        self.store.notify(events)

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
            if task["status"] in TERMINAL or task["status"] == "UNKNOWN" or task["recovery_required"]:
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
            return self.store.detail(db, task_id)
        return self._command(command_id, {"command": "authorize", "task_id": task_id, "authorization_id": authorization_id, "decision": decision}, operation)

    def execute_step(self, command_id, task_id, step_id):
        self._require_owner()
        canonical_id(step_id)
        self._expire_authorizations(task_id)
        def reserve(db):
            task = self._task(db, task_id)
            if task["status"] not in ("PLANNING", "AWAITING_CONFIRMATION", "EXECUTING") or task["active_execution_id"] or task["recovery_required"] or task["pause_requested"] or task["cancel_requested"]:
                raise AgentError("TASK_NOT_READY", "The task cannot start a tool in its current state.")
            step = self._step(db, task, step_id)
            if step["status"] != "PREPARED":
                raise AgentError("STEP_ALREADY_EXECUTED", "This step was already submitted; it cannot be replayed.")
            # Revalidate the exact persisted arguments and grant immediately before submit.
            self.executor.validate(step["tool_id"], step["input"])
            authorization = self.store.read(db, "authorizations", step["authorization_id"])
            validate_grant(authorization, step)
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
            return self.store.detail(db, task_id)
        self._dispatch_lock.acquire()
        dispatch_locked = True
        def release_dispatch():
            nonlocal dispatch_locked
            if dispatch_locked:
                dispatch_locked = False
                self._dispatch_lock.release()
        try:
            self._require_owner()
            detail, fresh = self.store.command(command_id, {"command": "execute", "task_id": task_id, "step_id": step_id}, reserve)
            if not fresh:
                return detail
            step = next(item for item in detail["steps"] if item["step_id"] == step_id)
            execution = next(item for item in detail["executions"] if item["execution_id"] == step["execution_id"])
            request_id = execution["request_id"]
            with self._activity_lock:
                self._active_requests.add(request_id)
            try:
                grant = next(item for item in detail["authorizations"] if item["authorization_id"] == step["authorization_id"])
                if expired(grant):
                    outcome = {"status": "FAILED", "executed": False, "verification_status": "FAILED", "error": {"code": "AUTHORIZATION_EXPIRED", "message": "The single-operation grant expired before native admission."}, "work_may_continue": False}
                else:
                    outcome = self.executor.execute(step["tool_id"], step["input"], request_id, on_submitted=release_dispatch)
            except Exception:
                outcome = {"status": "UNKNOWN", "executed": None, "verification_status": "UNKNOWN", "error": {"code": "EXECUTOR_OUTCOME_UNKNOWN", "message": "The executor outcome is uncertain; do not replay the operation."}, "work_may_continue": True}
        finally:
            release_dispatch()
        result = self._finish_execution(task_id, execution["execution_id"], outcome, command_id)
        if outcome.get("work_may_continue"):
            registered = self.executor.on_late_result(request_id, lambda value: self._late_result(task_id, execution["execution_id"], request_id, value))
            if not registered:
                self._release_request(request_id)
        else:
            with self._activity_lock:
                self._active_requests.discard(request_id)
        return result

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
            if not continuing and task["active_execution_id"] == execution_id:
                task["active_execution_id"] = None
            self.store.save(db, "tool_executions", execution)
            self.store.save(db, "task_steps", step)
            event_type = {"SUCCEEDED": "completed", "FAILED": "failed", "UNKNOWN": "unknown"}[execution["status"]]
            self.store.emit(db, task, f"tool.execution.{event_type}", {"execution_id": execution_id, "status": execution["status"], "verification_status": execution["verification_status"], "late": late}, command_id)
            if not late and task["status"] == "EXECUTING":
                target = "VERIFYING" if execution["status"] == "SUCCEEDED" else execution["status"]
                if target == "UNKNOWN":
                    task["recovery_required"] = True
                if target == "FAILED":
                    task["error"] = execution["error"] or {"code": "TOOL_FAILED", "message": "The tool reported definite failure."}
                self.store.transition(db, task, target, command_id)
            result = self.store.detail(db, task_id)
            if command_id:
                db.execute("UPDATE agent_commands SET response=? WHERE command_id=?", (encode(result), command_id))
            events = [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE rowid>? ORDER BY rowid", (previous_event,))]
        self.store.notify(events)
        return result

    def _late_result(self, task_id, execution_id, request_id, outcome):
        try:
            self._finish_execution(task_id, execution_id, outcome, late=True)
        finally:
            with self._activity_lock:
                self._active_requests.discard(request_id)

    def _control(self, command_id, task_id, action):
        def operation(db):
            task = self._task(db, task_id)
            if task["status"] in TERMINAL:
                raise AgentError("TASK_TERMINAL", "A terminal task cannot be controlled.")
            if action == "resume":
                if task["status"] != "PAUSED" or task["recovery_required"] or task["active_execution_id"] or task["active_verification_id"]:
                    raise AgentError("RECOVERY_REQUIRED", "Only a safely paused task can resume; uncertain operations require recovery.")
                step = self._step(db, task) if task["current_step_id"] else None
                target = "VERIFYING" if step and step["status"] == "SUCCEEDED" else "PLANNING"
                if step and step["status"] == "PREPARED":
                    authorization = self.store.read(db, "authorizations", step["authorization_id"])
                    target = "AWAITING_CONFIRMATION" if authorization["status"] != "GRANTED" else "PLANNING"
                task["pause_requested"] = False
                self.store.transition(db, task, target, command_id)
                self.store.emit(db, task, "task.resumed", {"status": target}, command_id)
            else:
                if action == "pause" and task["status"] == "UNKNOWN":
                    raise AgentError("RECOVERY_REQUIRED", "UNKNOWN requires a new read-only recovery check.")
                task["pause_requested" if action == "pause" else "cancel_requested"] = True
                if task["active_execution_id"]:
                    task["recovery_required"] = True
                    if task["status"] != "UNKNOWN":
                        self.store.transition(db, task, "UNKNOWN", command_id, f"{action}_requested_native_may_continue")
                    else:
                        self.store.emit(db, task, "task.status.changed", {"status": "UNKNOWN", "control_requested": action}, command_id)
                else:
                    target = "PAUSED" if action == "pause" else "CANCELLED"
                    self.store.transition(db, task, target, command_id)
                if action == "cancel":
                    for authorization in self.store.records(db, "authorizations", task_id):
                        if authorization["status"] in ("PENDING", "GRANTED"):
                            authorization["status"] = "REVOKED"
                            self.store.save(db, "authorizations", authorization)
            return self.store.detail(db, task_id)
        return self._command(command_id, {"command": action, "task_id": task_id}, operation)

    def pause_task(self, command_id, task_id):
        return self._control(command_id, task_id, "pause")

    def resume_task(self, command_id, task_id):
        return self._control(command_id, task_id, "resume")

    def cancel_task(self, command_id, task_id):
        return self._control(command_id, task_id, "cancel")

    def verify_task(self, command_id, task_id):
        return self._verify(command_id, task_id, recovering=False)

    def recover_task(self, command_id, task_id):
        return self._verify(command_id, task_id, recovering=True)

    def _verify(self, command_id, task_id, *, recovering):
        self._require_owner()
        def begin(db):
            task = self._task(db, task_id)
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
            return self.store.detail(db, task_id)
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
            step = next(item for item in detail["steps"] if item["step_id"] == detail["task"]["current_step_id"])
            request_id = str(uuid4())
            with self._activity_lock:
                self._active_requests.add(request_id)
            try:
                outcome = self.executor.verify(step, request_id, on_submitted=release_dispatch)
            except Exception:
                outcome = {"verification_status": "UNKNOWN", "error": {"code": "VERIFICATION_UNAVAILABLE", "message": "Fresh verification could not be completed."}}
        finally:
            release_dispatch()
        with self.store.transaction() as db:
            previous_event = db.execute("SELECT COALESCE(MAX(rowid),0) FROM agent_events").fetchone()[0]
            task = self._task(db, task_id)
            task["active_verification_id"] = None
            state = outcome.get("verification_status", "UNKNOWN")
            if state == "VERIFIED" and (not isinstance(outcome.get("evidence"), dict) or outcome["evidence"].get("fresh") is not True):
                state = "UNKNOWN"
                outcome = {**outcome, "error": {"code": "VERIFICATION_EVIDENCE_REQUIRED", "message": "Task completion requires fresh independent readback evidence."}}
            self.store.emit(db, task, {"VERIFIED": "verification.completed", "FAILED": "verification.failed"}.get(state, "verification.unknown"), {"step_id": step["step_id"], "verification_status": state}, command_id)
            if task["status"] == "VERIFYING":
                task["result"] = {"verification_status": state, "evidence": outcome.get("evidence"), "acceptance_condition": step["verification"], "mode": "manual_step_condition"}
                task["recovery_required"] = state == "UNKNOWN"
                if state == "VERIFIED":
                    target = "CANCELLED" if task["cancel_requested"] else "PAUSED" if task["pause_requested"] else "COMPLETED"
                else:
                    target = "FAILED" if state == "FAILED" else "UNKNOWN"
                task["error"] = outcome.get("error") if target in ("FAILED", "UNKNOWN") else None
                self.store.transition(db, task, target, command_id)
            result = self.store.detail(db, task_id)
            db.execute("UPDATE agent_commands SET response=? WHERE command_id=?", (encode(result), command_id))
            events = [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE rowid>? ORDER BY rowid", (previous_event,))]
        self.store.notify(events)
        if outcome.get("work_may_continue"):
            if not self.executor.on_late_result(request_id, lambda value: self._late_verification(task_id, request_id, value)):
                self._release_request(request_id)
        else:
            self._release_request(request_id)
        return result

    def _release_request(self, request_id):
        with self._activity_lock:
            self._active_requests.discard(request_id)

    def _late_verification(self, task_id, request_id, outcome):
        try:
            with self.store.transaction() as db:
                task = self._task(db, task_id)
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
            with self._activity_lock:
                active = bool(self._active_requests)
            if not active:
                self.ownership.close()
        # Active daemon native calls retain ownership until process exit; no pretend cancellation.
