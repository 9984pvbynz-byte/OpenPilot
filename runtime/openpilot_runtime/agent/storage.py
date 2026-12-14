"""Agent component migration and transactions on the existing ModelStore database."""

from contextlib import contextmanager
import hashlib
import json
from typing import Any, Callable
from uuid import uuid4

from ..model_provider.contracts import ModelProviderError
from ..model_provider.storage import ModelStore
from .contracts import AgentError, AgentEvent, TaskDetail, canonical_id, timestamp
from .state_machine import TERMINAL, check_transition

TABLE_KEYS = {"tasks": "task_id", "task_steps": "step_id", "tool_executions": "execution_id", "authorizations": "authorization_id"}


def encode(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise AgentError("INVALID_REQUEST", "A bounded JSON value is required.", 422) from None


def fingerprint(value: Any) -> str:
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


class AgentStore:
    def __init__(self, shared: ModelStore, on_event: Callable[[dict], None] | None = None):
        self.shared = shared
        self.on_event = on_event
        with self.transaction() as db:
            version = db.execute("SELECT value FROM schema_metadata WHERE name='agent_schema_version'").fetchone()
            if version is not None and version[0] != 1:
                raise AgentError("AGENT_SCHEMA_UNSUPPORTED", "The Agent component schema is unsupported.", 503)
            db.execute("CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, document TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS task_steps (step_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id), status TEXT NOT NULL, document TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS agent_events (event_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id), sequence INTEGER NOT NULL CHECK(sequence>0), document TEXT NOT NULL, UNIQUE(task_id,sequence))")
            db.execute("CREATE TABLE IF NOT EXISTS tool_executions (execution_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id), step_id TEXT NOT NULL REFERENCES task_steps(step_id), request_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL, document TEXT NOT NULL)")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_active_execution_per_task ON tool_executions(task_id) WHERE status='RUNNING'")
            db.execute("CREATE TABLE IF NOT EXISTS authorizations (authorization_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id), status TEXT NOT NULL, document TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS agent_commands (command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, response TEXT NOT NULL)")
            for table in ("task_steps", "tool_executions", "authorizations"):
                db.execute(f"CREATE INDEX IF NOT EXISTS {table}_by_task ON {table}(task_id)")
            db.execute("CREATE INDEX IF NOT EXISTS tasks_by_created ON tasks(created_at,task_id)")
            if version is None:
                db.execute("INSERT INTO schema_metadata(name,value) VALUES ('agent_schema_version',1)")

    @contextmanager
    def transaction(self):
        try:
            with self.shared._transaction() as db:
                yield db
        except ModelProviderError:
            raise AgentError("STORAGE_UNAVAILABLE", "Task storage could not complete the transaction.", 503) from None

    @staticmethod
    def read(db, table: str, item_id: str) -> dict:
        key = TABLE_KEYS[table]
        row = db.execute(f"SELECT document FROM {table} WHERE {key}=?", (item_id,)).fetchone()
        if row is None:
            raise AgentError("TASK_NOT_FOUND" if table == "tasks" else "RECORD_NOT_FOUND", "The requested task record does not exist.", 404)
        return json.loads(row[0])

    @staticmethod
    def save(db, table: str, value: dict) -> None:
        key = TABLE_KEYS[table]
        columns = [key, "status"]
        if table == "tasks":
            columns += ["created_at", "updated_at"]
        else:
            columns += ["task_id"]
        if table == "tool_executions":
            columns += ["step_id", "request_id"]
        columns += ["document"]
        values = [encode(value) if column == "document" else value[column] for column in columns]
        updates = ",".join(f"{column}=excluded.{column}" for column in columns if column != key)
        db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) ON CONFLICT({key}) DO UPDATE SET {updates}", values)

    @staticmethod
    def records(db, table: str, task_id: str) -> list[dict]:
        return [json.loads(row[0]) for row in db.execute(f"SELECT document FROM {table} WHERE task_id=? ORDER BY rowid", (task_id,))]

    def detail(self, db, task_id: str) -> dict:
        value = {"task": self.read(db, "tasks", task_id), "steps": self.records(db, "task_steps", task_id), "executions": self.records(db, "tool_executions", task_id), "authorizations": self.records(db, "authorizations", task_id)}
        return TaskDetail.model_validate(value).model_dump(mode="json")

    def emit(self, db, task: dict, event_type: str, data: dict | None = None, correlation_id: str | None = None) -> dict:
        task["last_sequence"] += 1
        task["version"] += 1
        task["updated_at"] = timestamp()
        event = AgentEvent(event_id=str(uuid4()), task_id=task["task_id"], sequence=task["last_sequence"], type=event_type, timestamp=task["updated_at"], source="runtime", data=data or {}, correlation_id=correlation_id).model_dump(mode="json")
        self.save(db, "tasks", task)
        db.execute("INSERT INTO agent_events(event_id,task_id,sequence,document) VALUES (?,?,?,?)", (event["event_id"], task["task_id"], event["sequence"], encode(event)))
        return event

    def transition(self, db, task: dict, target: str, correlation_id: str | None = None, reason: str | None = None) -> None:
        previous = task["status"]
        check_transition(previous, target)
        task["status"] = target
        if target == "EXECUTING" and task["started_at"] is None:
            task["started_at"] = timestamp()
        if target in TERMINAL:
            task["completed_at"] = timestamp()
        self.emit(db, task, "task.status.changed", {"previous_status": previous, "status": target, "reason": reason}, correlation_id)
        specialized = {"PAUSED": "paused", "CANCELLED": "cancelled", "COMPLETED": "completed", "FAILED": "failed", "UNKNOWN": "unknown"}.get(target)
        if specialized:
            self.emit(db, task, f"task.{specialized}", {"status": target}, correlation_id)

    def command(self, command_id: str, payload: dict, operation: Callable) -> tuple[dict, bool]:
        canonical_id(command_id)
        digest = fingerprint(payload)
        with self.transaction() as db:
            row = db.execute("SELECT fingerprint,response FROM agent_commands WHERE command_id=?", (command_id,)).fetchone()
            if row is not None:
                if row[0] != digest:
                    raise AgentError("COMMAND_CONFLICT", "This command ID was already used with different parameters.")
                return json.loads(row[1]), False
            previous = db.execute("SELECT COALESCE(MAX(rowid),0) FROM agent_events").fetchone()[0]
            response = operation(db)
            db.execute("INSERT INTO agent_commands(command_id,fingerprint,response) VALUES (?,?,?)", (command_id, digest, encode(response)))
            events = [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE rowid>? ORDER BY rowid", (previous,))]
        self.notify(events)
        return response, True

    def notify(self, events: list[dict]) -> None:
        if self.on_event:
            for event in events:
                try:
                    self.on_event(event)
                except Exception:
                    pass  # Committed events remain available for replay.

    def get_task(self, task_id: str) -> dict:
        canonical_id(task_id)
        with self.transaction() as db:
            return self.detail(db, task_id)

    def list_tasks(self, limit: int = 50) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise AgentError("INVALID_REQUEST", "Task limit must be between 1 and 100.", 422)
        with self.transaction() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT document FROM tasks ORDER BY created_at DESC,task_id DESC LIMIT ?", (limit,))]

    def list_events(self, task_id: str, after_sequence: int = 0, limit: int = 100) -> list[dict]:
        canonical_id(task_id)
        if type(after_sequence) is not int or after_sequence < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise AgentError("INVALID_REQUEST", "The event cursor or limit is invalid.", 422)
        with self.transaction() as db:
            self.read(db, "tasks", task_id)
            return [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE task_id=? AND sequence>? ORDER BY sequence LIMIT ?", (task_id, after_sequence, limit))]
