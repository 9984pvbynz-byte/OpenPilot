"""Immutable history views, reusable only while their SQLite lineage is known."""

from bisect import bisect_left
from collections import OrderedDict
from collections.abc import Sequence
import json
from sys import getsizeof
from typing import Any

from .contracts import AgentError, Authorization, TaskStep, ToolExecution

HISTORY = {
    "task_steps": ("steps", TaskStep),
    "tool_executions": ("executions", ToolExecution),
    "authorizations": ("authorizations", Authorization),
}


def encode(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise AgentError("INVALID_REQUEST", "A bounded JSON value is required.", 422) from None


def normalize(table: str, raw: str) -> str:
    model = HISTORY[table][1]
    try:
        return encode(model.model_validate(json.loads(raw)).model_dump(mode="json"))
    except (TypeError, ValueError, RecursionError, AgentError):
        raise AgentError("STORAGE_UNAVAILABLE", "Invalid task history document.", 503) from None


class DocumentCache:
    """Shared only within one store, under its transaction lock. No mutable results."""

    def __init__(self, max_bytes=2 * 1024 * 1024, max_entries=2048):
        self.max_bytes, self.max_entries = max_bytes, max_entries
        self._entries = OrderedDict()
        self._bytes = 0

    def canonical(self, table: str, raw: str) -> str:
        # Always compare the actual live document. Versions can be rolled back;
        # a grant can change without incrementing the parent task version.
        key = (table, raw)
        entry = self._entries.get(key)
        if entry is not None:
            self._entries.move_to_end(key)
            return entry[0]
        document = normalize(table, raw)
        # Older rows may omit default fields. Keep a single string in the common case.
        size = getsizeof(raw)
        if document == raw:
            document = raw
        else:
            size += getsizeof(document)
        if size <= self.max_bytes and self.max_entries > 0:
            while self._bytes + size > self.max_bytes or len(self._entries) >= self.max_entries:
                _, (_, removed) = self._entries.popitem(last=False)
                self._bytes -= removed
            self._entries[key] = (document, size)
            self._bytes += size
        return document


class HistoryRows(Sequence[dict]):
    """No live cursor or shared Python objects escape the transaction."""

    def __init__(self, documents, *, rowids=(), size=None):
        self._documents = tuple(documents)
        self._rowids = tuple(rowids)
        self._size = sum(map(len, self._documents)) if size is None else size

    @property
    def documents(self) -> tuple[str, ...]:
        return self._documents

    def updated(self, rowid: int, document: str):
        """Preserve ORDER BY rowid and leave in-flight snapshots untouched."""
        ids, docs = self._rowids, self._documents
        i = bisect_left(ids, rowid)
        replace = i < len(ids) and ids[i] == rowid
        if not replace:
            ids = ids[:i] + (rowid,) + ids[i:]
        size = self._size + len(document) - (len(docs[i]) if replace else 0)
        return HistoryRows(docs[:i] + (document,) + docs[i + int(replace):], rowids=ids, size=size)

    def contains_row(self, rowid: int) -> bool:
        i = bisect_left(self._rowids, rowid)
        return i < len(self._rowids) and self._rowids[i] == rowid

    def __len__(self):
        return len(self._documents)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [json.loads(raw) for raw in self._documents[index]]
        return json.loads(self._documents[index])

    def encoded(self) -> str:
        return "[" + ",".join(self._documents) + "]"

    def content_bytes(self) -> int:
        # encode() is ASCII. The brackets are counted by the containing object.
        return self._size + max(0, len(self) - 1)

    def unpack(self) -> list[dict]:
        return json.loads(self.encoded())


class LiveHistory:
    """Bounded write-through views under ModelStore's transaction lock."""

    def __init__(self, max_bytes=2 * 1024 * 1024, max_entries=12):
        self.max_bytes, self.max_entries = max_bytes, max_entries
        self._entries = OrderedDict()
        self.invalidate()

    def invalidate(self):
        self._entries.clear()
        self._bytes = self._changes = 0
        self._connection = self._version = self._revision = None
        self._active = False

    def begin(self, db):
        # Only compare data_version on the same connection, after BEGIN IMMEDIATE.
        # total_changes also covers other users of the shared connection.
        version = db.execute("PRAGMA main.data_version").fetchone()[0]
        if db is not self._connection or self._version != version or db.total_changes != self._changes:
            self.invalidate()
        self._connection, self._version = db, version
        self._changes, self._revision = db.total_changes, None
        self._active = True

    def finish(self, db):
        self.valid(db)
        self._active = False

    def wrote(self, count=1):
        if self._active:
            self._changes += count

    def valid(self, db):
        # Do not learn a new baseline mid-transaction: unknown SQL could be
        # rolled back to a savepoint without a change in total_changes.
        if (not self._active or self._connection is not db or not db.in_transaction or db.total_changes != self._changes
                or (self._revision is not None and self._revision != db.execute(
                    "SELECT MAX(revision) FROM agent_record_versions").fetchone()[0])):
            self.invalidate()
            return False
        return True

    def get(self, key):
        rows = self._entries.get(key)
        if rows is not None:
            self._entries.move_to_end(key)
        return rows

    def _drop(self, key):
        self._bytes -= self._entries.pop(key).content_bytes()

    def put(self, key, rows):
        if key in self._entries:
            self._drop(key)
        size = rows.content_bytes()
        if size > self.max_bytes or self.max_entries <= 0:
            return
        while self._bytes + size > self.max_bytes or len(self._entries) >= self.max_entries:
            self._drop(next(iter(self._entries)))
        self._entries[key] = rows
        self._bytes += size

    def changed(self, table, task_id, rowid, document, revision):
        # A caller using ModelStore directly owns its own commit or rollback.
        # Let total_changes invalidate those writes at the next begin().
        if not self._active:
            return
        # ROLLBACK TO followed by another write can reuse a revision number.
        # Check continuity on every write, not just the final watermark.
        if self._revision is not None and revision != self._revision + 1:
            self.invalidate()
            return
        self._revision = revision
        self.wrote(2)  # Live upsert and its immutable revision.
        for key in tuple(self._entries):
            if key[0] == table and key[1] != task_id and self._entries[key].contains_row(rowid):
                self._drop(key)  # An upsert moved a record between tasks.
        key = table, task_id
        rows = self.get(key)
        if rows is not None:
            self.put(key, rows.updated(rowid, document))


def encode_detail(detail: dict) -> str:
    """Exactly encode(detail), including ASCII escapes, key order and defaults."""
    return "{" + ",".join(
        encode(key) + ":" + (value.encoded() if isinstance(value, HistoryRows) else encode(value))
        for key, value in sorted(detail.items())
    ) + "}"


def detail_bytes(detail: dict) -> int:
    """Exact encoded length without copying every array into one large string."""
    outer = {k: [] if isinstance(v, HistoryRows) else v for k, v in detail.items()}
    return len(encode(outer)) + sum(v.content_bytes() for v in detail.values() if isinstance(v, HistoryRows))


def materialize(detail: dict) -> dict:
    """Public responses and custom planners get ordinary, detached JSON lists."""
    return {k: v.unpack() if isinstance(v, HistoryRows) else v for k, v in detail.items()}
