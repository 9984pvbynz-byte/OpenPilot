"""Opt-in: real planning model, synthetic UI only, no user task storage."""

import argparse
from contextlib import closing, nullcontext
from hashlib import sha256
import json
from pathlib import Path
from queue import Empty, Queue
import sys
from time import monotonic
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "runtime"), str(ROOT / "runtime" / "tests"), str(ROOT / "scripts" / "fixtures")]

from live_model import isolated_models
from openpilot_runtime.agent.authorization import scope_for
from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.state_machine import TERMINAL
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import CAPABILITIES, COMPARE, INSPECT, LIST, READ_TEXT, SET_VALUE
from openpilot_runtime.desktop_worker import DesktopWorker
from openpilot_runtime.model_api import ModelApi
from openpilot_runtime.model_provider import ModelProviderError
from openpilot_runtime.text_comparison import CONTEXT, compare_texts
from test_agent_reading import Documents, LINES, PREFIX
from test_agent_sequence import Form, NAMES

VALUES = ["成都", "青羊区", "到货后通知"]
GOALS = {
    "east": "请依次阅读「分拣单（1）」和「分拣单（2）」两个窗口的正文末尾，再回答东区的分拣码是什么。答案只写代码，引用完整的东区分拣码原文（不含图标）。",
    "west": "请依次阅读「分拣单（1）」和「分拣单（2）」两个窗口的正文末尾，再回答西区的分拣码是什么。答案只写代码，引用完整的西区分拣码原文（不含图标）。",
    "compare": "请逐字比对「分拣单（2）」和「分拣单（1）」两个窗口的正文，前者为左侧，后者为右侧，指出第一处差异并引用两侧原文。",
    "locate": "请在「配送表单」窗口将「城市」字段替换为「成都」。不要修改其他字段，不要提交。",
    "form": "城市=成都；区域=青羊区；备注=到货后通知",
    "natural": "请在配送表单中把城市填为成都，区域填为青羊区，备注填为到货后通知。不要提交。",
}


class AcceptanceError(Exception):
    """Only fixed local diagnostic codes are safe to report."""


def require(condition, code):
    if not condition:
        raise AcceptanceError(code)


class Synthetic:
    """Unlike the unit-test doubles, respect the model's actual window filter."""

    def list_windows(self, title, max_windows):
        rows = super().list_windows(title, max_windows)["windows"]
        matches = [w for w in rows if (title or "").casefold() in w["title"].casefold()]
        return {"windows": matches[:max_windows], "truncated": len(matches) > max_windows}

    def capabilities(self, target, control):
        data = super().capabilities(target, control)
        data["patterns"]["InvokePattern"] = False
        data["is_read_only"] = isinstance(self, Documents)
        data["allowed_operations"] = [] if data["is_read_only"] else ["set-value"]
        return data

    def invoke(self, **kwargs):
        raise AssertionError("UNEXPECTED_ACTION")


class ReadOnly(Synthetic, Documents):
    set_value = Synthetic.invoke

    def sources(self):
        return [{"target": {"hwnd": window["hwnd"], "pid": window["pid"]},
                 "title": window["title"], "control": {"runtime_id": [42, 1]}}
                for window in self.windows]

    def verify(self, detail, case):
        require(self.calls == 0 and self.bodies == [PREFIX + line for line in LINES]
                and all(a["risk_level"] == "LOW" for a in detail["authorizations"]), "READ_ONLY_CHECK")


class Reading(ReadOnly):
    def quote_text(self, sources, source_index, quote_start, quote):
        expected = {w["hwnd"]: sha256(body.encode()).hexdigest()
                    for w, body in zip(self.windows, self.bodies, strict=True)}
        require(len(sources) == len(expected) and
                {s["source"]["target"]["hwnd"]: s["digest"] for s in sources} == expected,
                "INCOMPLETE_QUOTE_SOURCES")
        return super().quote_text(sources, source_index, quote_start, quote)

    def verify(self, detail, case):
        super().verify(detail, case)
        result = detail["task"]["result"]
        index = 1 if case == "east" else 0
        line = LINES[index]
        body = self.bodies[index]
        require(result["mode"] == "auto_text_answer" and result["answer"] == line.split("：")[1], "WRONG_ANSWER")
        reads = [step["input"] for step in detail["steps"] if step["tool_id"] == READ_TEXT]
        require([item["source"] for item in reads] == self.sources() and all(item["start"] == 0 for item in reads),
                "WRONG_READING_SOURCES")
        require(self.quote_reads == 2, "MISSING_QUOTE_READBACK")
        require(result["evidence"] == {"fresh": True, "property": "quote_text", "observed": {
            "title": self.windows[index]["title"], "length": len(body),
            "quote_start": body.index(line) + 1, "quote": line,
        }}, "WRONG_CITATION")


class Comparison(ReadOnly):
    """Request the reverse of enumeration order. Preview values share a long prefix."""

    def __init__(self):
        super().__init__()
        self.comparisons = 0

    def compare_values(self, left, right):
        require([left, right] == self.sources()[::-1], "WRONG_COMPARISON_SOURCES")
        self.comparisons += 1
        return compare_texts(left["title"], self.bodies[1], right["title"], self.bodies[0])

    def verify(self, detail, case):
        super().verify(detail, case)
        require(self.comparisons == 2 and sum(s["tool_id"] == COMPARE for s in detail["steps"]) == 1,
                "MISSING_COMPARISON_READBACK")
        result = detail["task"]["result"]
        start = len(PREFIX) - CONTEXT
        expected = {"equal": False, "single_change": False, "first_difference": len(PREFIX) + 1}
        for side, index in (("left", 1), ("right", 0)):
            body = self.bodies[index]
            expected[side] = {"title": self.windows[index]["title"], "length": len(body),
                              "quote_start": start + 1, "quote": body[start:]}
        require(result["mode"] == "auto_value_comparison" and result["evidence"] == {
            "fresh": True, "property": "compare_values", "observed": expected,
        }, "WRONG_COMPARISON")


class Delivery(Synthetic, Form):
    def window(self):
        return {**super().window(), "title": "配送表单"}

    def set_value(self, target, control, value, *, precondition=None):
        require(expected_write(len(self.writes), target, control, value), "UNEXPECTED_WRITE")
        return super().set_value(target, control, value, precondition=precondition)

    def verify(self, detail, case):
        result = detail["task"]["result"]
        require(self.writes == list(enumerate(VALUES)) and self.values == VALUES, "WRONG_FORM")
        require(result["mode"] == "auto_value_sequence" and len(result["checks"]) == len(VALUES), "MISSING_CHECK")
        require(detail["steps"][0]["field_plan"] == [
            {"field": name, "value": value} for name, value in zip(NAMES, VALUES, strict=True)
        ], "WRONG_PLAN")
        require([s["tool_id"] for s in detail["steps"]] == [LIST, INSPECT, CAPABILITIES, SET_VALUE] * len(VALUES),
                "WRONG_FORM_STEPS")
        writes = [step for step in detail["steps"] if step["tool_id"] == SET_VALUE]
        for i, (step, check) in enumerate(zip(writes, result["checks"], strict=True)):
            expected = {**step["verification"], "fresh": True, "observed": VALUES[i]}
            require((i + 1, i) in self.reads and (len(VALUES), i) in self.reads
                    and check == {"step_id": step["step_id"], "evidence": expected}, "WRONG_READBACK")
            if i < len(VALUES) - 1:
                require(step["continue_after_verify"] and step["verified_evidence"] == expected, "MISSING_PROGRESS")


class Locate(Delivery):
    def set_value(self, target, control, value, *, precondition=None):
        require(not self.writes, "UNEXPECTED_SECOND_WRITE")
        return super().set_value(target, control, value, precondition=precondition)

    def verify(self, detail, case):
        require([s["tool_id"] for s in detail["steps"]] == [LIST, INSPECT, CAPABILITIES, SET_VALUE],
                "WRONG_LOCATE_STEPS")
        require(self.writes == [(0, VALUES[0])] and self.values == [VALUES[0], "原值1", "原值2"], "WRONG_FIELD")
        step = detail["steps"][-1]
        result = detail["task"]["result"]
        require(self.reads == [(0, 0), (1, 0)] and not step["continue_after_verify"]
                and result["mode"] == "auto_step_condition"
                and result["evidence"] == {**step["verification"], "fresh": True, "observed": VALUES[0]},
                "WRONG_LOCATE_READBACK")


def expected_write(i, target, control, value):
    return (i < len(VALUES) and target == {"hwnd": 9, "pid": 20}
            and control == {"runtime_id": [42, i]} and value == VALUES[i])


def run(case, *, per_step=False):
    desktop = {"east": Reading, "west": Reading, "compare": Comparison, "locate": Locate,
               "natural": Delivery, "form": Delivery}[case]()
    strategy = "per_step" if per_step else ("local_forms" if case in ("natural", "form") else "local_plans")
    expected_approvals = {"form": len(VALUES), "locate": 1}.get(case, 0)
    access = "full" if case == "natural" else "confirm"
    signals = Queue()
    calls = []

    def audit(event):
        calls.append((event, monotonic()))
        if event != "request":
            print(case, len(calls) // 2, event, flush=True)

    def notify(event):
        if event["type"] == "task.status.changed":
            status = event["data"]["status"]
            if status in TERMINAL or status in ("UNKNOWN", "AWAITING_CONFIRMATION"):
                signals.put(status)

    def planner_for(models):
        planner = models.planner()
        if per_step:
            planner.local_forms = False
            planner.local_plans = False
        return planner

    service, adapter = isolated_models(audit)
    with (closing(ModelApi(service, adapter)) as models,
          closing(DesktopWorker(lambda: nullcontext(desktop))) as worker,
          closing(ExecutionController(AgentStore(models.service().store, notify), ToolExecutor(worker),
                                      planner=planner_for(models))) as ctl):
        start = monotonic()
        task_id = ctl.create_task(str(uuid4()), GOALS[case], mode="auto", access=access)["task"]["task_id"]
        approvals = 0
        while signals.get(timeout=max(0, start + 240 - monotonic())) == "AWAITING_CONFIRMATION":
            grant, = [a for a in ctl.list_authorizations(task_id) if a["status"] == "PENDING"]
            scope = grant["requested_scope"]
            args = scope["input"]
            require(approvals < expected_approvals and grant["risk_level"] == "HIGH" and scope["tool_id"] == SET_VALUE
                    and scope.get("continue_after_verify", False) == (approvals < expected_approvals - 1)
                    and expected_write(approvals, args["target"], args["control"], args["value"]), "WRONG_GRANT")
            ctl.decide_authorization(str(uuid4()), task_id, grant["authorization_id"], "grant")
            approvals += 1
        elapsed = monotonic() - start
        detail = ctl.get_task(task_id)
        task = detail["task"]
        require(task["status"] == "COMPLETED", (task["error"] or {}).get("code", "NOT_COMPLETED"))
        require(task["result"]["verification_status"] == "VERIFIED", "NOT_VERIFIED")
        require(approvals == expected_approvals, "WRONG_APPROVAL_COUNT")
        model_calls = len(calls) // 2
        require([ev for ev, _ in calls] == ["request", "response"] * model_calls, "UNPAIRED_CALL")
        expected_calls = len(detail["steps"]) if per_step else (2 if case in ("east", "west", "locate") else 1)
        require(model_calls == expected_calls, f"EXPECTED_{expected_calls}_MODEL_CALLS_GOT_{model_calls}")
        if strategy == "local_plans":
            kind = "read" if case in ("east", "west") else case
            titles = ["配送表单"] if kind == "locate" else [w["title"] for w in desktop.windows]
            expected_plan = {"kind": kind, "titles": titles[::-1] if kind == "compare" else titles,
                             "control": "城市" if kind == "locate" else None, "start": 0 if kind == "read" else None}
            first = detail["steps"][0]
            require(first["tool_id"] == LIST and first.get("observation_plan") == expected_plan, "WRONG_OBSERVATION_PLAN")
        for step, grant, execution in zip(detail["steps"], detail["authorizations"], detail["executions"], strict=True):
            require(grant["status"] == "CONSUMED" and grant["granted_scope"] == grant["requested_scope"] == scope_for(step)
                    and step["execution_id"] == execution["execution_id"]
                    and step["status"] == execution["status"] == "SUCCEEDED", "INCOMPLETE_EXECUTION")
        desktop.verify(detail, case)
        model_time = sum(end - begin for (_, begin), (_, end) in zip(calls[::2], calls[1::2], strict=True))
        print(json.dumps({"case": case, "status": "VERIFIED", "desktop": "synthetic", "steps": len(detail["steps"]),
                          "approvals": approvals, "writes": desktop.calls, "events": task["last_sequence"],
                          "strategy": strategy, "model_calls": model_calls,
                          "usage_requests": adapter.usage_requests,
                          "usage": adapter.tokens if adapter.usage_requests == model_calls else None,
                          "model_s": round(model_time, 3), "elapsed_s": round(elapsed, 3)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-step", action="store_true", help="Use a model call per tool for the baseline.")
    parser.add_argument("cases", nargs="*", metavar="CASE", help=", ".join(GOALS))
    options = parser.parse_args()
    cases = options.cases or ["east", "form"]
    if set(cases) - GOALS.keys():
        parser.error("Choose from: " + ", ".join(GOALS))
    for name in cases:
        try:
            run(name, per_step=options.per_step)
        except (ModelProviderError, AgentError) as exc:
            sys.exit(f"{name}: {exc.code}")
        except Empty:
            sys.exit(f"{name}: acceptance deadline reached; in-flight model work may continue.")
        except AcceptanceError as exc:
            sys.exit(f"{name}: {exc}")
        except Exception as exc:
            sys.exit(f"{name}: unexpected {type(exc).__name__}")
