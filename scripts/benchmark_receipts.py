"""Offline storage experiment only. Each run uses a fresh, in-memory SQLite DB."""

from contextlib import closing
import json
import sqlite3
import zlib

from openpilot_runtime.agent.storage import encode


COLLECTIONS = ("steps", "executions", "authorizations")


def active_bytes(db):
    """Count table and index pages only, including overflow but excluding freelist."""
    if not db.execute("SELECT sqlite_compileoption_used('ENABLE_DBSTAT_VTAB')").fetchone()[0]:
        return None
    return db.execute("""
        SELECT sum(pgsize) FROM dbstat WHERE name IN (
            SELECT name FROM sqlite_schema WHERE tbl_name IN
                ('agent_commands', 'agent_record_versions', 'versions')
        )
    """).fetchone()[0]


def versioned(db, revision, detail, previous):
    """The fixture appends records and updates them in place; never removes them."""
    if "task" not in detail:
        return encode(detail)  # Planning already returns a task, not a full detail.
    assert set(detail) == {"task", *COLLECTIONS}
    task = detail["task"]
    for kind in COLLECTIONS:
        prior = previous.get((task["task_id"], kind), [])
        current = detail[kind]
        assert len(current) >= len(prior)
        for pos, item in enumerate(current):
            if pos >= len(prior) or prior[pos] != item:
                db.execute("INSERT INTO versions VALUES (?,?,?,?,?)",
                           (task["task_id"], kind, pos, revision, encode(item)))
        previous[task["task_id"], kind] = current
    return encode({"task": task, "revision": revision})


def restore(db, payload):
    receipt = json.loads(payload)
    if "revision" not in receipt:
        return receipt
    task = receipt["task"]
    detail = {"task": task, **{kind: [] for kind in COLLECTIONS}}
    # Last change per position at the receipt's revision, even after settlement.
    for kind, pos, document in db.execute("""
        SELECT kind, pos, document FROM versions
        WHERE task_id=? AND revision<=? ORDER BY kind,pos,revision
    """, (task["task_id"], receipt["revision"])):
        items = detail[kind]
        if pos == len(items):
            items.append(None)
        items[pos] = json.loads(document)
    return detail


def measure(db, snapshots, fingerprints, strategy):
    db.execute("""CREATE TABLE agent_commands (
        command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, response TEXT NOT NULL)""")
    if strategy == "versioned":
        db.execute("""CREATE TABLE versions (
            task_id TEXT, kind TEXT, pos INTEGER, revision INTEGER, document TEXT NOT NULL,
            PRIMARY KEY(task_id,kind,pos,revision)) WITHOUT ROWID""")
    previous = {}
    settled = {}
    for revision, (command_id, result) in enumerate(snapshots, start=1):
        if strategy == "versioned":
            payload = versioned(db, revision, result, previous)
        elif strategy == "zlib":
            payload = zlib.compress(encode(result).encode("ascii"))
        else:
            payload = encode(result)
        if command_id in settled:
            db.execute("UPDATE agent_commands SET response=? WHERE command_id=?", (payload, command_id))
        else:
            db.execute("INSERT INTO agent_commands VALUES (?,?,?)", (command_id, fingerprints[command_id], payload))
        settled[command_id] = result
    db.commit()
    assert settled.keys() == fingerprints.keys()
    checked = 0
    for command_id, digest, payload in db.execute("SELECT * FROM agent_commands"):
        assert digest == fingerprints[command_id]
        if strategy == "versioned":
            actual = encode(restore(db, payload))
        elif strategy == "zlib":
            actual = zlib.decompress(payload).decode("ascii")
        else:
            actual = payload
        assert actual == encode(settled[command_id]), (strategy, command_id)
        checked += 1
    assert checked == len(settled)
    response = db.execute("SELECT sum(length(CAST(response AS BLOB))) FROM agent_commands").fetchone()[0]
    documents = 0
    if strategy == "versioned":
        documents = db.execute("SELECT sum(length(CAST(document AS BLOB))) FROM versions").fetchone()[0]
    return {
        "response_and_document_bytes": response + documents,
        "active_bytes": active_bytes(db),
        "sqlite_bytes": db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0],
        "checked": checked,
    }


def compare(snapshots, fingerprints):
    results = {"writes_including_reservations": len(snapshots)}
    for strategy in ("full", "zlib", "versioned"):
        with closing(sqlite3.connect(":memory:")) as db:
            results[strategy] = measure(db, snapshots, fingerprints, strategy)
    return results
