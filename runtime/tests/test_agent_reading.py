"""Exercise the automatic reading loop without a native desktop or network adapter."""

from contextlib import nullcontext
from hashlib import sha256
import json

import pytest

from fixtures.agent_runtime import Desktop
from openpilot_runtime import text_reading
from openpilot_runtime.agent.controller import ExecutionController
from openpilot_runtime.agent.storage import AgentStore
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import CAPABILITIES, INSPECT, LIST, QUOTE_TEXT, READ_TEXT, SET_VALUE
from openpilot_runtime.desktop_worker import DesktopWorker
from test_agent_loop import start, uid, wait_for
from test_agent_planner import configured, reply

PREFIX = "仅本地可见" + "甲" * 4090 + "🚚" + "乙" * 2048 + "\r\n📌"
LINES = ["西区分拣码：W-27", "东区分拣码：E-36"]


class Documents(Desktop):
    def __init__(self):
        super().__init__()
        self.windows = [{**self.window(), "hwnd": 80 + i, "title": f"分拣单（{i + 1}）"} for i in range(2)]
        self.bodies = [PREFIX + line for line in LINES]
        self.quote_reads = 0
        self.change_on_read = None

    def list_windows(self, title, max_windows):
        return {"windows": self.windows, "truncated": False}

    def inspect(self, target, **kwargs):
        return {**super().inspect(target, **kwargs), "window": self.windows[target["hwnd"] - 80]}

    def capabilities(self, target, control):
        data = super().capabilities(target, control)
        data["patterns"]["TextPattern"] = True
        body = self.bodies[target["hwnd"] - 80]
        return {**data, "window": self.windows[target["hwnd"] - 80],
                "current_value": body[:1024], "value_truncated": len(body) > 1024}

    def read_text(self, source, start, digest):
        return text_reading.read_text(self.bodies[source["target"]["hwnd"] - 80], start, digest)

    def quote_text(self, sources, source_index, quote_start, quote):
        self.quote_reads += 1
        if self.quote_reads == self.change_on_read:
            # Change the unquoted window outside both excerpts, keeping both lengths.
            other = 1 - source_index
            self.bodies[other] = "改" + self.bodies[other][1:]
        texts = [self.bodies[item["source"]["target"]["hwnd"] - 80] for item in sources]
        return text_reading.quote_text(texts, sources, source_index, quote_start, quote)


def decide(channel, request, credential):
    """Use only the current model input to choose the next step and extract the answer."""
    observation = json.loads(request.messages[-1].content)
    segments = observation["segments"]
    if not observation["windows"]:
        return reply(LIST, title="分拣单")
    if len(segments) == 2:
        region = observation["goal"][:2]
        selected, = (s for s in segments if region in s["text"])
        quote = selected["text"].split("📌")[-1]
        return reply(QUOTE_TEXT, control=selected["ref"], quote=quote, answer=quote.split("：")[-1])
    if len(observation["sources"]) > len(segments):
        return reply(READ_TEXT, control=observation["sources"][-1]["ref"], start=0)
    if observation["controls"] and not observation["capabilities"]:
        return reply(CAPABILITIES, control=observation["controls"][0]["ref"])
    window = next(w for w in observation["windows"] if not w["inspected"])
    return reply(INSPECT, window=window["ref"])


@pytest.fixture
def reading(configured):
    planner, adapter = configured
    adapter.generate.side_effect = decide
    desktop = Documents()
    worker = DesktopWorker(lambda: nullcontext(desktop))
    controller = ExecutionController(AgentStore(planner.service.store), ToolExecutor(worker), planner=planner)
    yield controller, desktop, adapter
    controller.close()
    worker.close()


@pytest.mark.parametrize("index", [0, 1])
def test_automatic_answer_comes_from_the_matching_tail_and_a_fresh_read(reading, index):
    ctl, desktop, adapter = reading
    line = LINES[index]
    tid = start(ctl, f"{line[:2]}的分拣码是什么？请根据两份分拣单的末尾回答，并引用原文。")
    detail = wait_for(ctl, tid, "COMPLETED")
    assert [s["tool_id"] for s in detail["steps"]] == [
        LIST, INSPECT, CAPABILITIES, READ_TEXT, INSPECT, CAPABILITIES, READ_TEXT, QUOTE_TEXT,
    ]
    assert desktop.calls == 0 and desktop.quote_reads == 2
    assert len(detail["authorizations"]) == 8
    assert all(a["risk_level"] == "LOW" and a["status"] == "CONSUMED" for a in detail["authorizations"])

    prompts = [call.args[1].messages[-1].content for call in adapter.generate.call_args_list]
    assert len(prompts) == 8 and max(map(len, prompts)) <= 65_536
    segments, sources = [], []
    for i, (window, body) in enumerate(zip(desktop.windows, desktop.bodies), 1):
        segments.append({"ref": f"r{i}", "source": f"s{i}", "start": len(body) - 1023,
                         "length": len(body), "text": body[-1024:]})
        target = {"hwnd": window["hwnd"], "pid": window["pid"]}
        source = {"title": window["title"], "target": target, "control": {"runtime_id": [42, 1]}}
        sources.append({"source": source, "digest": sha256(body.encode()).hexdigest()})
    for raw, count in zip(prompts, [0, 0, 0, 0, 1, 1, 1, 2], strict=True):
        assert json.loads(raw)["segments"] == segments[:count]
        assert not any(part in raw for part in ("仅本地可见", '"hwnd"', '"pid"', '"runtime_id"', '"digest"'))
        assert not any(item["digest"] in raw for item in sources)
    condition = {"property": "quote_text", "sources": sources, "source_index": index,
                 "quote_start": len(PREFIX) + 1, "quote": line}
    observed = {"title": desktop.windows[index]["title"], "length": len(desktop.bodies[index]),
                "quote_start": len(PREFIX) + 1, "quote": line}
    assert detail["task"]["result"] == {
        "mode": "auto_text_answer", "answer": line.split("：")[-1], "verification_status": "VERIFIED",
        "acceptance_condition": condition, "evidence": {"fresh": True, "property": "quote_text", "observed": observed},
    }


@pytest.mark.parametrize("repeat", [False, True])
def test_sequential_read_beyond_eight_steps(reading, repeat):
    ctl, desktop, adapter = reading

    def read_next(channel, request, credential):
        observation = json.loads(request.messages[-1].content)
        if not observation["sources"]:
            return decide(channel, request, credential)
        start = 1
        if observation["segments"]:
            last = observation["segments"][-1]
            if "📌" in last["text"]:
                if repeat:
                    return reply(READ_TEXT, control=last["source"], start=1)
                quote = last["text"].split("📌")[-1]
                return reply(QUOTE_TEXT, control=last["ref"], quote=quote, answer=quote.split("：")[-1])
            start = last["start"] + len(last["text"])
            if start > last["length"]:
                return reply("stop")
        return reply(READ_TEXT, control=observation["sources"][0]["ref"], start=start)

    adapter.generate.side_effect = read_next
    tid = start(ctl, "从头逐段阅读第一份分拣单，找出📌后的分拣码并引用原文。")
    detail = wait_for(ctl, tid, "FAILED" if repeat else "COMPLETED")
    tools = [step["tool_id"] for step in detail["steps"]]
    assert adapter.generate.call_count == 11 and desktop.calls == 0
    assert tools == [LIST, INSPECT, CAPABILITIES] + [READ_TEXT] * 7 + ([] if repeat else [QUOTE_TEXT])
    if repeat:
        assert detail["task"]["error"]["code"] == "PLANNER_NO_PROGRESS"
        assert len(detail["executions"]) == 10 and desktop.quote_reads == 0
        return
    first_page = ctl.list_events(tid, limit=100)
    remaining = ctl.list_events(tid, after_sequence=first_page[-1]["sequence"])
    assert len(first_page) == 100 and remaining
    assert [event["sequence"] for event in first_page + remaining] == list(range(1, detail["task"]["last_sequence"] + 1))
    result = detail["task"]["result"]
    assert result["verification_status"] == "VERIFIED" and result["answer"] == "W-27"
    assert result["evidence"]["observed"]["quote_start"] == len(PREFIX) + 1
    assert desktop.quote_reads == 2


@pytest.mark.parametrize("change_on_read,status", [(1, "FAILED"), (2, "UNKNOWN")])
def test_changed_uncited_document_prevents_answer_even_when_the_tail_is_identical(reading, change_on_read, status):
    ctl, desktop, adapter = reading
    desktop.change_on_read = change_on_read
    tid = start(ctl, "东区的分拣码是什么？请根据两份分拣单的末尾回答，并引用原文。")
    task = wait_for(ctl, tid, status)["task"]
    assert adapter.generate.call_count == 8 and desktop.quote_reads == change_on_read
    assert task["error"]["code"] == "TEXT_CHANGED"
    assert not (task["result"] or {}).get("answer")
    assert not any(e["type"] == "task.completed" for e in ctl.list_events(tid))
    assert desktop.calls == 0


@pytest.mark.parametrize("tool", [SET_VALUE, QUOTE_TEXT])
def test_controller_rejects_writes_and_unread_quotes_even_with_full_access(reading, tool):
    ctl, desktop, adapter = reading
    if tool == SET_VALUE:
        desktop.bodies[0] = desktop.value  # Otherwise writable, with a complete before-value.
    original = ctl.loop.planner

    def forged(detail):
        if len(detail["steps"]) < 4:
            return original(detail)
        source = detail["steps"][-1]["input"]["source"]
        if tool == SET_VALUE:
            return tool, {"target": source["target"], "control": source["control"], "value": "unexpected"}
        # Real citation in a known document, but outside the requested tail.
        digest = detail["executions"][-1]["output"]["digest"]
        return tool, {"sources": [{"source": source, "digest": digest}], "source_index": 0,
                      "quote_start": 1, "quote": "仅本地可见", "answer": "仅本地可见"}

    ctl.loop.planner = forged
    tid = ctl.create_task(uid(), "分拣单末尾写了什么？", mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "FAILED")
    assert detail["task"]["error"]["code"] == "PLANNER_INVALID_RESPONSE"
    assert adapter.generate.call_count == 4
    assert desktop.calls == desktop.quote_reads == 0
    assert all(a["risk_level"] == "LOW" for a in detail["authorizations"])
    for records in ("steps", "executions"):
        assert [s["tool_id"] for s in detail[records]] == [LIST, INSPECT, CAPABILITIES, READ_TEXT]
