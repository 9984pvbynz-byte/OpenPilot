"""Agent component migration and transactions on the existing ModelStore database."""

from contextlib import ExitStack, closing, contextmanager
import hashlib
import json
from typing import Any, Callable
from uuid import uuid4

from ..model_provider.contracts import ModelProviderError
from ..model_provider.storage import ModelStore
from .contracts import (
    AgentError, AgentEvent, Task, TaskDetail, canonical_id, timestamp,
)
from .history import HISTORY, DocumentCache, HistoryRows, LiveHistory, encode, encode_detail, materialize
from .ownership import ExecutionOwnership
from .state_machine import TERMINAL, check_transition

TABLE_KEYS = {"tasks": "task_id", "task_steps": "step_id", "tool_executions": "execution_id", "authorizations": "authorization_id"}


def fingerprint(value: Any) -> str:
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def _append_version(db, table: str, value: dict) -> tuple[int, str]:
    kind, model = HISTORY[table]
    # Freeze the response shape (including defaults absent on v1 records) now,
    # rather than applying whatever defaults a future Runtime happens to use.
    document = model.model_validate(value).model_dump(mode="json")
    canonical = encode(document)
    inserted = db.execute("""
        INSERT INTO agent_record_versions(task_id,kind,record_id,document) VALUES (?,?,?,?)
    """, (document["task_id"], kind, document[TABLE_KEYS[table]], canonical))
    return inserted.lastrowid, canonical


def _install_history(db) -> None:
    db.execute("""CREATE TABLE agent_record_versions (
        revision INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
        kind TEXT NOT NULL, record_id TEXT NOT NULL, document TEXT NOT NULL)""")
    db.execute("CREATE INDEX history_by_record ON agent_record_versions(task_id,kind,record_id)")
    # Existing full command responses stay self-contained. Seed only the current
    # records for commands issued after the upgrade, preserving their list order.
    for table in HISTORY:
        for record_id, task_id, raw in db.execute(
                f"SELECT {TABLE_KEYS[table]},task_id,document FROM {table} ORDER BY rowid"):
            try:
                document = json.loads(raw)
                if document[TABLE_KEYS[table]] != record_id or document["task_id"] != task_id:
                    raise ValueError()
                _append_version(db, table, document)
            except (KeyError, TypeError, ValueError, RecursionError, AgentError):
                raise AgentError("STORAGE_UNAVAILABLE", "Could not migrate task history.", 503) from None
    db.execute("INSERT OR REPLACE INTO schema_metadata(name,value) VALUES ('agent_schema_version',2)")


def _receipt(db, command_id: str, response: dict) -> str:
    if "task" not in response:  # Planning returns a Task, without any child collections.
        return encode(response)
    revision = db.execute("SELECT COALESCE(MAX(revision),0) FROM agent_record_versions").fetchone()[0]
    # Identical to fingerprint([command_id, revision, response]). Replay still
    # uses the independent full-object encoder to verify the original response.
    digest = hashlib.sha256(f'[{encode(command_id)},{revision},'.encode("ascii"))
    digest.update(encode_detail(response).encode("ascii"))
    digest.update(b"]")
    return encode({"receipt": 2, "task": response["task"], "revision": revision,
                   "checksum": digest.hexdigest()})


def _replay(db, command_id: str, raw: str, *, task_only: bool) -> dict:
    try:
        saved = json.loads(raw)
        if "receipt" not in saved:
            # Return the legacy JSON exactly, without adding new optional fields.
            (Task if task_only else TaskDetail).model_validate(saved)
            return saved
        revision = saved["revision"]
        if task_only or saved["receipt"] != 2 or type(revision) is not int or revision < 0:
            raise ValueError()
        task = saved["task"]
        result = {"task": task, **{kind: [] for kind, _ in HISTORY.values()}}
        # First appearance fixes display order. Only fetch the last document for
        # each stable identity as of this command, never the current live rows.
        for kind, document in db.execute("""
            SELECT v.kind,v.document FROM (
                SELECT MIN(revision) AS first_seen, MAX(revision) AS last_seen
                FROM agent_record_versions WHERE task_id=? AND revision<=?
                GROUP BY kind,record_id
            ) AS versions JOIN agent_record_versions AS v ON v.revision=versions.last_seen
            ORDER BY versions.first_seen
        """, (task["task_id"], revision)):
            result[kind].append(json.loads(document))
        if fingerprint([command_id, revision, result]) != saved["checksum"]:
            raise ValueError()
        return result
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError, AgentError):
        raise AgentError("STORAGE_UNAVAILABLE", "The original command receipt is unavailable.", 503) from None


class AgentStore:
    def __init__(self, shared: ModelStore, on_event: Callable[[dict], None] | None = None):
        self.shared = shared
        self.on_event = on_event
        self._documents = DocumentCache()
        self._live = LiveHistory()
        with ExitStack() as migration, self.transaction() as db:
            version = db.execute("SELECT value FROM schema_metadata WHERE name='agent_schema_version'").fetchone()
            if version is not None and version[0] not in (1, 2):
                raise AgentError("AGENT_SCHEMA_UNSUPPORTED", "The Agent component schema is unsupported.", 503)
            existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {*TABLE_KEYS, "agent_commands", "agent_events"}
            if version is None:
                if existing.intersection(required | {"agent_record_versions"}):
                    raise AgentError("STORAGE_UNAVAILABLE", "Missing Agent schema version.", 503)
            else:
                if version[0] == 1:
                    # An already running v1 writer cannot maintain v2 revisions.
                    migration.enter_context(closing(ExecutionOwnership(shared.path))).require()
                # Recreating an empty command table would silently disable deduplication.
                if version[0] == 2:
                    required.add("agent_record_versions")
                if not required.issubset(existing):
                    raise AgentError("STORAGE_UNAVAILABLE", "The Agent history is incomplete.", 503)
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
            if version is None or version[0] == 1:
                _install_history(db)

    @contextmanager
    def transaction(self):
        # Hold the reentrant lock through COMMIT failure handling: no other
        # transaction can see a rolled-back view before it is invalidated.
        with self.shared.lock:
            try:
                with self.shared._transaction() as db:
                    self._live.begin(db)
                    yield db
                    self._live.finish(db)
            except BaseException as exc:
                self._live.invalidate()
                if isinstance(exc, ModelProviderError):
                    raise AgentError("STORAGE_UNAVAILABLE", "Task storage could not complete the transaction.", 503) from None
                raise

    @staticmethod
    def read(db, table: str, item_id: str) -> dict:
        key = TABLE_KEYS[table]
        row = db.execute(f"SELECT document FROM {table} WHERE {key}=?", (item_id,)).fetchone()
        if row is None:
            raise AgentError("TASK_NOT_FOUND" if table == "tasks" else "RECORD_NOT_FOUND", "The requested task record does not exist.", 404)
        return json.loads(row[0])

    def save(self, db, table: str, value: dict) -> None:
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
        returning = " RETURNING rowid" if table in HISTORY else ""
        changed = db.execute(
            f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) "
            f"ON CONFLICT({key}) DO UPDATE SET {updates} WHERE {table}.document <> excluded.document{returning}", values)
        if table == "tasks":
            self._live.wrote(changed.rowcount)
        elif row := changed.fetchone():
            revision, document = _append_version(db, table, value)
            self._live.changed(table, value["task_id"], row[0], document, revision)

    @staticmethod
    def records(db, table: str, task_id: str) -> list[dict]:
        return [json.loads(row[0]) for row in db.execute(f"SELECT document FROM {table} WHERE task_id=? ORDER BY rowid", (task_id,))]

    def history_rows(self, db, table: str, task_id: str) -> HistoryRows:
        if table not in HISTORY:
            raise ValueError("Unknown history collection")
        if not self._live.valid(db):
            return self._load_history(db, table, task_id)
        key = table, task_id
        rows = self._live.get(key)
        if rows is None:
            rows = self._load_history(db, table, task_id)
            self._live.put(key, rows)
        return rows

    def _load_history(self, db, table: str, task_id: str) -> HistoryRows:
        rowids, documents = [], []
        for rowid, raw in db.execute(f"SELECT rowid,document FROM {table} WHERE task_id=? ORDER BY rowid", (task_id,)):
            rowids.append(rowid)
            documents.append(self._documents.canonical(table, raw))
        return HistoryRows(documents, rowids=rowids)

    def snapshot(self, db, task_id: str) -> dict:
        task = Task.model_validate(self.read(db, "tasks", task_id)).model_dump(mode="json")
        return {"task": task, **{kind: self.history_rows(db, table, task_id)
                                 for table, (kind, _) in HISTORY.items()}}

    def detail(self, db, task_id: str) -> dict:
        return materialize(self.snapshot(db, task_id))

    @staticmethod
    def open_grants(db, task_id: str) -> list[dict]:
        # Finish the SELECT before a caller updates the same table.
        return [json.loads(row[0]) for row in db.execute("""
            SELECT document FROM authorizations WHERE task_id=?
            AND status IN ('PENDING','GRANTED') ORDER BY rowid
        """, (task_id,))]

    def emit(self, db, task: dict, event_type: str, data: dict | None = None, correlation_id: str | None = None) -> dict:
        task["last_sequence"] += 1
        task["version"] += 1
        task["updated_at"] = timestamp()
        event = AgentEvent(event_id=str(uuid4()), task_id=task["task_id"], sequence=task["last_sequence"], type=event_type, timestamp=task["updated_at"], source="runtime", data=data or {}, correlation_id=correlation_id).model_dump(mode="json")
        self.save(db, "tasks", task)
        db.execute("INSERT INTO agent_events(event_id,task_id,sequence,document) VALUES (?,?,?,?)", (event["event_id"], task["task_id"], event["sequence"], encode(event)))
        self._live.wrote()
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
                return _replay(db, command_id, row[1], task_only=payload["command"] in (
                    "plan", "fail_plan", "yield_desktop"
                )), False
            previous = db.execute("SELECT COALESCE(MAX(rowid),0) FROM agent_events").fetchone()[0]
            response = operation(db)
            db.execute("INSERT INTO agent_commands(command_id,fingerprint,response) VALUES (?,?,?)",
                       (command_id, digest, _receipt(db, command_id, response)))
            self._live.wrote()
            events = [json.loads(row[0]) for row in db.execute("SELECT document FROM agent_events WHERE rowid>? ORDER BY rowid", (previous,))]
        self.notify(events)
        return response, True

    def settle(self, db, command_id: str, response: dict) -> None:
        updated = db.execute("UPDATE agent_commands SET response=? WHERE command_id=?",
                             (_receipt(db, command_id, response), command_id))
        if updated.rowcount != 1:
            raise AgentError("STORAGE_UNAVAILABLE", "The command reservation is missing.", 503)
        self._live.wrote()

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
