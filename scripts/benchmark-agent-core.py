"""Exercise the Agent loop against a temporary SQLite DB, fake model and shifting form.

Run from the repository root with runtime/.venv/Scripts/python.exe -B
scripts/benchmark-agent-core.py [--fields 3 --rounds 1] [--engine python] [--local-forms].
Default: preserve the historical one-model-call-per-tool workload.
baseline: current Python without loop reuse, NOT an older release.
python and rust: reuse enabled. All three use the same history storage.
Each JSON line is one fresh process or the median for a group of samples.
"""

import argparse
from contextlib import closing, contextmanager, nullcontext
import ctypes
import json
from math import ceil
from pathlib import Path
from queue import Queue
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns
from unittest.mock import patch

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
sys.path[:0] = [str(RUNTIME), str(RUNTIME / "tests")]

import test_agent_planner as planner
import test_agent_sequence as sequence
from openpilot_runtime.agent import history
from openpilot_runtime.agent.authorization import scope_for
from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.planner import _Observations
from openpilot_runtime.agent.state_machine import TERMINAL
from openpilot_runtime.agent.storage import AgentStore, encode, fingerprint
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import CAPABILITIES, INSPECT, LIST, SET_VALUE
from openpilot_runtime.desktop_worker import DesktopWorker


def memory_mib():
    """Windows process peak working set since launch and current private commit."""
    if sys.platform != "win32":
        return {}
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), ("sizes", ctypes.c_size_t * 9)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    query = kernel.K32GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return {"peak_working_mib": round(counters.sizes[0] / 2**20, 3),
            "private_mib": round(counters.sizes[-1] / 2**20, 3)}


class TimedStore(AgentStore):
    """Keep command inputs for retry checks, never the growing response snapshots."""

    def __init__(self, database):
        self.signals = Queue()
        self.requests = {}
        self.history_ns = self.transition_ns = self.transitions = 0
        self.history_counts = {"collections": 0, "logical_rows": 0, "scanned": 0,
                               "normalized": 0, "expanded": 0, "observation_steps": 0, "tree_builds": 0}
        super().__init__(database, self.on_status)

    def on_status(self, event):
        if event["type"] == "task.status.changed":
            status = event["data"]["status"]
            if status in TERMINAL or status in ("UNKNOWN", "AWAITING_CONFIRMATION"):
                self.signals.put(status)

    def command(self, command_id, payload, operation):
        response, fresh = super().command(command_id, payload, operation)
        assert fresh and command_id not in self.requests
        self.requests[command_id] = payload
        return response, fresh

    def history_rows(self, db, table, task_id):
        start = perf_counter_ns()
        result = super().history_rows(db, table, task_id)
        self.history_ns += perf_counter_ns() - start
        self.history_counts["collections"] += 1
        self.history_counts["logical_rows"] += len(result)
        return result

    def _load_history(self, db, table, task_id):
        # Count rows returned by the history SELECT, not entries in a reused view.
        result = super()._load_history(db, table, task_id)
        self.history_counts["scanned"] += len(result)
        return result

    def transition(self, *args, **kwargs):
        start = perf_counter_ns()
        super().transition(*args, **kwargs)
        self.transition_ns += perf_counter_ns() - start
        self.transitions += 1


@contextmanager
def count_reads(counts):
    """Count history reads and observation rebuilding during the task, before command retries."""
    normalize = history.normalize
    unpack = history.HistoryRows.unpack
    getitem = history.HistoryRows.__getitem__
    apply_step = _Observations._apply
    build_tree = _Observations._tree

    def normalized(table, raw):
        counts["normalized"] += 1
        return normalize(table, raw)

    def expanded(rows):
        counts["expanded"] += len(rows)
        return unpack(rows)

    def selected(rows, index):
        result = getitem(rows, index)
        counts["expanded"] += len(result) if isinstance(index, slice) else 1
        return result

    def applied(self, task, step, execution):
        counts["observation_steps"] += 1
        return apply_step(self, task, step, execution)

    def built(self, output):
        counts["tree_builds"] += 1
        return build_tree(self, output)

    with (patch.object(history, "normalize", normalized),
          patch.object(history.HistoryRows, "unpack", expanded),
          patch.object(history.HistoryRows, "__getitem__", selected),
          patch.object(_Observations, "_apply", applied),
          patch.object(_Observations, "_tree", built)):
        yield


def run_task(controller, values, access):
    # Include argument preparation/FFI in both timings, not the preceding SQLite fetch.
    select = controller.loop._next
    decisions_us = []

    def timed_next(detail):
        tick = perf_counter_ns()
        result = select(detail)
        decisions_us.append((perf_counter_ns() - tick) / 1000)
        return result

    controller.loop._next = timed_next
    if len(values) == 24:
        marks = []
        begin = controller.begin_planning

        def marked(*args, **kwargs):
            marks.append((perf_counter_ns(), controller.store.history_counts["scanned"]))
            return begin(*args, **kwargs)

        controller.begin_planning = marked
    approved = 0
    start = perf_counter_ns()
    task_id = sequence.fill(controller, values, access=access)
    while (status := controller.store.signals.get(timeout=60)) == "AWAITING_CONFIRMATION":
        grant, = [a for a in controller.list_authorizations(task_id) if a["status"] == "PENDING"]
        assert access == "confirm" and grant["risk_level"] == "HIGH"
        assert grant["requested_scope"]["input"]["value"] == values[approved]
        controller.decide_authorization(sequence.uid(), task_id, grant["authorization_id"], "grant")
        approved += 1
    elapsed = (perf_counter_ns() - start) / 1e6
    assert status == "COMPLETED", controller.get_task(task_id)["task"]["error"]
    assert approved == (len(values) if access == "confirm" else 0)
    store = controller.store
    timings = {"task_ms": round(elapsed, 3), "history_read_ms": round(store.history_ns / 1e6, 3),
               "transition_ms": round(store.transition_ns / 1e6, 3),
               "next_ms": round(sum(decisions_us) / 1000, 3),
               "next_p50_us": round(median(decisions_us), 3),
               "next_p95_us": round(sorted(decisions_us)[ceil(len(decisions_us) * .95) - 1], 3),
               **memory_mib()}
    if len(values) == 24:
        # Four whole fields per interval, excluding startup and the final verification sweep.
        assert len(marks) == 4 * len(values)
        for name, first, last in (("early", 2, 5), ("middle", 10, 13), ("late", 20, 23)):
            start_ns, before = marks[4 * (first - 1)]
            end_ns, after = marks[4 * last]
            timings[name + "_ms"] = round((end_ns - start_ns) / 1e6, 3)
            timings[name + "_scanned"] = after - before
    return task_id, approved, len(decisions_us), timings


def validate(detail, form, values):
    task = detail["task"]
    assert task["status"] == "COMPLETED" and task["result"]["verification_status"] == "VERIFIED"
    assert form.writes == list(enumerate(values)) and form.values[:len(values)] == values
    assert all((i + 1, i) in form.reads and (len(values), i) in form.reads for i in range(len(values)))
    assert [s["tool_id"] for s in detail["steps"]] == [LIST, INSPECT, CAPABILITIES, SET_VALUE] * len(values)
    for step, execution, grant in zip(detail["steps"], detail["executions"], detail["authorizations"], strict=True):
        assert step["status"] == execution["status"] == "SUCCEEDED"
        assert step["execution_id"] == execution["execution_id"] and step["authorization_id"] == grant["authorization_id"]
        assert grant["status"] == "CONSUMED" and grant["requested_scope"] == grant["granted_scope"] == scope_for(step)
    for i, (step, check) in enumerate(zip(detail["steps"][3::4], task["result"]["checks"], strict=True)):
        evidence = {**step["verification"], "observed": values[i], "fresh": True}
        assert evidence["control"]["runtime_id"] == [42, i]
        assert check == {"step_id": step["step_id"], "evidence": evidence}


def event_trace(store, task):
    """Ignore timestamps and random UUIDs but preserve order, ID references and event contents."""
    events = []
    while len(events) < task["last_sequence"]:
        batch = store.list_events(task["task_id"], len(events), 500)
        assert batch
        for event in batch:
            assert event["sequence"] == len(events) + 1
            events.append([event["type"], event["correlation_id"], event["data"]])
    aliases = {}
    normalized = re.sub(r'"[0-9a-f-]{36}"', lambda m: str(aliases.setdefault(m[0], len(aliases))), encode(events))
    return fingerprint(normalized)


def replay(store, final):
    def unexpected(db):
        raise AssertionError("A command retry invoked the operation")

    times = []
    for command_id, request in store.requests.items():
        start = perf_counter_ns()
        result, fresh = AgentStore.command(store, command_id, request, unexpected)
        times.append((perf_counter_ns() - start) / 1e6)
        assert not fresh
        if request["command"] == "authorize":
            assert result["authorizations"][-1]["status"] == "GRANTED"
        if request["command"] == "execute":
            assert result["task"]["status"] == "VERIFYING"
        try:
            AgentStore.command(store, command_id, {**request, "changed": True}, unexpected)
        except AgentError as exc:
            assert exc.code == "COMMAND_CONFLICT"
        else:
            raise AssertionError("Accepted changed parameters")
    assert result == final == store.get_task(final["task"]["task_id"])
    return {"replay_ms": round(sum(times), 3), "replay_p95_ms": round(sorted(times)[ceil(len(times)*.95)-1], 3)}


def recovery(model, options):
    """A separate uncertain write, then a controller restart, not an OS crash."""
    form = sequence.Form()
    store = AgentStore(model.service.store)
    settled = Event()

    class Interrupted(ExecutionController):
        def execute_step(self, *args, **kwargs):
            result = super().execute_step(*args, **kwargs)
            if result["task"]["status"] == "UNKNOWN":
                settled.set()
            return result

    with closing(DesktopWorker(lambda: nullcontext(form))) as worker:
        executor = ToolExecutor(worker)
        with closing(Interrupted(store, executor, planner=model, **options)) as controller:
            tid = sequence.fill(controller, ["unknown", "must-not-run"])
            assert settled.wait(10) and form.writes == [(0, "unknown")]
        start = perf_counter_ns()
        with closing(ExecutionController(store, executor, planner=model, **options)) as restarted:
            restart_ms = (perf_counter_ns() - start) / 1e6
            task = restarted.get_task(tid)["task"]
            assert task["status"] == "UNKNOWN" and task["recovery_required"]
            reads = len(form.reads)
            start = perf_counter_ns()
            recovered = restarted.recover_task(sequence.uid(), tid)
            recover_ms = (perf_counter_ns() - start) / 1e6
            assert recovered["task"]["status"] == "PAUSED" and recovered["steps"][-1]["status"] == "UNKNOWN"
            assert form.reads[reads:] == [(1, 0)] and form.writes == [(0, "unknown")]
            return {"restart_ms": round(restart_ms, 3), "recover_ms": round(recover_ms, 3)}


def sample(directory, engine, fields, access, *, local_forms=False):
    values = [f"V{i:02}" for i in range(fields)]
    names = [f"F{i:02}" for i in range(max(fields, 24))]
    context = nullcontext()
    if engine == "rust":
        from openpilot_runtime.agent.native_core import NativeAgentCore
        context = NativeAgentCore()
    with (patch.object(sequence, "NAMES", names),
          contextmanager(planner.configured.__wrapped__)(directory) as (model, adapter),
          context as core):
        assert (core is not None) == (engine == "rust")
        options = {"core": core, "reuse_detail": engine != "baseline"}
        form = sequence.Form()
        model.local_forms = local_forms
        adapter.generate.side_effect = sequence.decide
        store = TimedStore(model.service.store)
        with (closing(DesktopWorker(lambda: nullcontext(form))) as worker,
              closing(ExecutionController(store, ToolExecutor(worker), planner=model, **options)) as controller):
            if engine == "rust":
                assert controller.core is core
            with count_reads(store.history_counts):
                task_id, approved, decisions, timings = run_task(controller, values, access)
                counts = store.history_counts.copy()
            detail = controller.get_task(task_id)
            validate(detail, form, values)
            model_calls = adapter.generate.call_count  # Exclude the separate recovery task below.
            assert len(detail["steps"]) == fields * 4
            assert model_calls == (1 if local_forms else fields * 4)
            assert len(store.requests) == 1 + 13 * fields + approved
            trace = event_trace(store, detail["task"])
            timings.update(replay(store, detail))
            assert form.writes == list(enumerate(values))
        timings.update(recovery(model, options))
        return {"engine": engine, "access": access, "steps": len(detail["steps"]),
                "strategy": "local_forms" if local_forms else "per_step", "model_calls": model_calls,
                "writes": fields, "approvals": approved, "retries": len(store.requests),
                "events": detail["task"]["last_sequence"], "trace": trace, "history": counts,
                "decisions": decisions, "transitions": store.transitions, "metrics": timings}


def main():
    if not __debug__:
        raise RuntimeError("Run without -O to keep verification checks enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    variants = ["baseline", "python", "rust"]
    parser.add_argument("--engine", choices=["all", *variants], default="all")
    parser.add_argument("--access", choices=("both", "full", "confirm"), default="both")
    parser.add_argument("--fields", type=int, default=24)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--local-forms", action="store_true", help="Use local form planning after the first model reply.")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fields < 2 or args.rounds < 1:
        parser.error("Specify at least two fields and one round.")
    if args.worker:
        assert args.engine != "all" and args.access != "both"
        with TemporaryDirectory(prefix="openpilot-core-") as root:
            print(json.dumps(sample(Path(root), args.engine, args.fields, args.access, local_forms=args.local_forms)))
        return
    engines = variants if args.engine == "all" else [args.engine]
    for access in (["full", "confirm"] if args.access == "both" else [args.access]):
        results = {engine: [] for engine in engines}
        reference = None
        for index in range(args.rounds):
            offset = index % len(engines)
            for engine in engines[offset:] + engines[:offset]:
                command = [sys.executable, "-B", __file__, "--worker", "--engine", engine,
                           "--access", access, "--fields", str(args.fields)]
                if args.local_forms:
                    command.append("--local-forms")
                row = json.loads(subprocess.check_output(command, timeout=120))
                print(json.dumps({"round": index + 1, **row}), flush=True)
                if reference is None:
                    reference = row["trace"]
                assert reference == row["trace"], "Event, state or permission sequence differs"
                results[engine].append(row["metrics"])
        for engine, rows in results.items():
            metrics = {k: round(median(row[k] for row in rows), 3) for k in rows[0]}
            print(json.dumps({"engine": engine, "access": access, "rounds": len(rows),
                              "strategy": "local_forms" if args.local_forms else "per_step", "median": metrics}), flush=True)


if __name__ == "__main__":
    main()
