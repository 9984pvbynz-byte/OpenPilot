"""Measure isolated Agent command snapshots with the project's dev dependencies.

Run: runtime/.venv/Scripts/python.exe -B scripts/benchmark-agent-commands.py [--confirm] [--local-forms]
Default: preserve the historical one-model-call-per-tool workload.
Each JSON line describes one synthetic task. sqlite_bytes includes the pages of
the isolated receipt tables and their indexes, not the user's database. Replay
checks, offline storage comparisons and request measurement are outside the timer.
"""

import argparse
from contextlib import contextmanager, nullcontext
import json
from math import ceil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
from unittest.mock import patch

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
sys.path[:0] = [str(RUNTIME), str(RUNTIME / "tests")]

import test_agent_planner as planner
import test_agent_sequence as sequence
from benchmark_receipts import active_bytes, compare
from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.history import materialize
from openpilot_runtime.agent.storage import AgentStore, encode, fingerprint
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.model_provider import ModelStore
from openpilot_runtime.model_provider.openai_compatible import OpenAICompatibleAdapter


class RecordingStore(AgentStore):
    def __init__(self, database):
        super().__init__(database)
        self.requests = {}
        self.responses = {}
        self.snapshots = []

    def record(self, command_id, response):
        response = materialize(response)
        self.responses[command_id] = response
        self.snapshots.append((command_id, response))

    def command(self, command_id, payload, operation, **options):
        result, fresh = super().command(command_id, payload, operation, **options)
        assert fresh and command_id not in self.requests
        self.requests[command_id] = payload
        self.record(command_id, result)
        return result, fresh


class RecordingController(ExecutionController):
    # These two operations replace their initial reservation with a settled result.
    def execute_step(self, command_id, *args, **options):
        result = super().execute_step(command_id, *args, **options)
        self.store.record(command_id, result)
        return result

    def verify_task(self, command_id, *args, **options):
        result = super().verify_task(command_id, *args, **options)
        self.store.record(command_id, result)
        if result["task"]["status"] == "COMPLETED":
            self.finished.set()
        return result


def unexpected_operation(db):
    raise AssertionError("Replay attempted to run the original operation")


def measure_commands(store):
    with store.transaction() as db:
        rows = db.execute("""
            SELECT command_id, fingerprint, length(CAST(command_id AS BLOB)),
                   length(CAST(fingerprint AS BLOB)), length(CAST(response AS BLOB))
            FROM agent_commands
        """).fetchall()
        count, documents = db.execute("""
            SELECT count(*), sum(length(CAST(document AS BLOB))) FROM agent_record_versions
        """).fetchone()
        path = Path(store.shared.path)
        wal = Path(str(path) + "-wal")
        live = {
            "active_bytes": active_bytes(db),
            "version_rows": count, "version_document_bytes": documents,
            "database_logical_bytes": db.execute("PRAGMA page_count").fetchone()[0]
                                      * db.execute("PRAGMA page_size").fetchone()[0],
            "database_file_bytes": path.stat().st_size,
            "wal_file_bytes": wal.stat().st_size if wal.exists() else 0,
        }
    assert len(rows) == len(store.requests)
    logical_bytes = 0
    timings = []
    for command_id, digest, *_ in rows:
        payload = store.requests[command_id]
        assert digest == fingerprint(payload)
        start = time.perf_counter_ns()
        result, fresh = AgentStore.command(store, command_id, payload, unexpected_operation)
        timings.append((time.perf_counter_ns() - start) / 1e6)
        expected = encode(store.responses.pop(command_id))
        assert not fresh and encode(result) == expected, f"Wrong response for {command_id}"
        logical_bytes += len(expected.encode("ascii"))
        try:
            AgentStore.command(store, command_id, {**payload, "changed": True}, unexpected_operation)
        except AgentError as exc:
            assert exc.code == "COMMAND_CONFLICT"
        else:
            raise AssertionError(f"Conflicting payload accepted for {command_id}")
    timings.sort()
    return {
        "live": live,
        "replay_ms": {str(p): round(timings[ceil(len(rows)*p/100)-1], 3) for p in (50, 95)},
        "commands": len(rows),
        "snapshots": len(store.snapshots),
        "comparison": compare(store.snapshots, {row[0]: row[1] for row in rows}),
        "command_id_bytes": sum(row[2] for row in rows),
        "fingerprint_bytes": sum(row[3] for row in rows),
        "response_bytes": sum(row[4] for row in rows),
        "uncompressed_response_bytes": logical_bytes,
        "replays_checked": len(rows),
    }


def measure_requests(adapter):
    """Use the real payload builder but replace the network boundary."""
    sizes = []

    def collect(channel, path, method, key, timeout, payload):
        sizes.append(len(json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("ascii")))
        return {"choices": [{"message": {"role": "assistant", "content": "{}"}, "finish_reason": "stop"}]}

    transport = OpenAICompatibleAdapter()
    calls = adapter.generate.call_args_list
    with patch.object(transport, "_exchange", collect):
        for call in calls:
            channel, request, _ = call.args
            transport.generate(channel, request)
    return {
        "request_bytes": sum(sizes),
        "observation_peak_chars": max(len(c.args[1].messages[-1].content) for c in calls),
    }


def benchmark(fields, database_path, *, access="full", local_forms=False):
    values = [f"V{i:02}" for i in range(fields)]
    names = [f"F{i:02}" for i in range(24)]
    database = ModelStore(database_path)
    # Share the exact AG-12 mock model and rearranging form. No user database,
    # real credential store, Windows UIA objects or network connections.
    with (patch.object(sequence, "NAMES", names),
          patch.object(planner, "ModelStore", return_value=database),
          contextmanager(planner.configured.__wrapped__)(Path(".")) as (model, adapter)):
        model.local_forms = local_forms
        adapter.generate.side_effect = sequence.decide
        form = sequence.Form()
        worker = DesktopWorker(lambda: nullcontext(form))
        store = RecordingStore(database)
        ctl = RecordingController(store, ToolExecutor(worker), planner=model)
        ctl.finished = Event()
        try:
            start = time.perf_counter()
            task_id = sequence.fill(ctl, values, access=access)
            approved = 0
            while time.perf_counter() - start < 60:
                with store.transaction() as db:
                    status = db.execute("SELECT status FROM tasks WHERE task_id=?", (task_id,)).fetchone()[0]
                if status in ("COMPLETED", "FAILED", "UNKNOWN", "CANCELLED"):
                    break
                if access == "confirm" and status == "AWAITING_CONFIRMATION":
                    # The status can lag a grant. Only approve a new pending write.
                    pending = [a for a in ctl.list_authorizations(task_id) if a["status"] == "PENDING"]
                    if pending:
                        grant, = pending
                        assert grant["risk_level"] == "HIGH"
                        assert grant["requested_scope"]["input"]["value"] == values[approved]
                        ctl.decide_authorization(sequence.uid(), task_id, grant["authorization_id"], "grant")
                        approved += 1
                time.sleep(0.005)
            seconds = round(time.perf_counter() - start, 3)
            detail = ctl.get_task(task_id)
            assert status == "COMPLETED" and ctl.finished.wait(2), detail["task"]["error"]
            assert approved == (fields if access == "confirm" else 0)
            assert len(detail["steps"]) == 4 * fields
            assert adapter.generate.call_count == (1 if local_forms else 4 * fields)
            checks = detail["task"]["result"]["checks"]
            assert len(checks) == fields
            for index, check in enumerate(checks):
                step = detail["steps"][4 * index + 3]
                evidence = {**step["verification"], "observed": values[index], "fresh": True}
                assert check == {"step_id": step["step_id"], "evidence": evidence}
                assert evidence["control"]["runtime_id"] == [42, index]
            measured = measure_commands(store)
            assert form.writes == list(enumerate(values))
            assert ctl.get_task(task_id) == detail
            return {
                "access": access, "approved": approved,
                "strategy": "local_forms" if local_forms else "per_step", "model_calls": adapter.generate.call_count,
                "fields": fields, "steps": len(detail["steps"]), "seconds": seconds,
                "events": detail["task"]["last_sequence"], "detail_bytes": len(encode(detail)),
                **measured, **measure_requests(adapter),
            }
        finally:
            ctl.close()
            worker.close()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O to keep the verification checks enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm", action="store_true", help="Grant each synthetic write individually.")
    parser.add_argument("--local-forms", action="store_true", help="Use local form planning after the first model reply.")
    args = parser.parse_args()
    access = "confirm" if args.confirm else "full"
    for count in (3, 6, 12, 24):
        with TemporaryDirectory(prefix="openpilot-receipts-") as directory:
            result = benchmark(count, Path(directory) / "test.db", access=access, local_forms=args.local_forms)
            print(json.dumps(result), flush=True)
