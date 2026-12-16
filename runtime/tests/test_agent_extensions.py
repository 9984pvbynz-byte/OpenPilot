"""Exercise the catalog and local handlers without injecting inputs into the user's desktop."""

from collections import Counter
from concurrent.futures import Future
from hashlib import sha256
import json
import os
from uuid import uuid4

import pytest

from openpilot_runtime.agent.catalog import EXTENSIONS, local_goal, unavailable
from openpilot_runtime.agent.browser_tools import allowed_address
from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.tool_executor import ToolExecutor
from openpilot_runtime.agent.tools import ToolRegistry
from openpilot_runtime.agent.window_actions import _key_events
from openpilot_runtime.agent.workspace import Workspace
from openpilot_runtime.windows_uia import DesktopError


def test_registry_is_disjoint_and_bounded():
    registry = ToolRegistry()
    definitions = registry.list_definitions()
    assert len({tool["tool_id"] for tool in definitions}) == len(definitions) == 107
    assert len(json.dumps(definitions).encode()) < 4 * 1024 * 1024
    additions = [item for item in definitions if item["tool_id"] in EXTENSIONS]
    assert Counter(item["entry"] for item in additions) == {"both": 16, "manual": 82}
    assert len({item["category"] for item in additions}) == 12
    for tool in additions:
        identifier = tool["tool_id"]
        spec = EXTENSIONS[identifier]
        assert tool["unavailable_reason"] == unavailable(identifier)
        assert tool["required_permissions"] == [spec["permission"]]
        assert tool["risk_level"] == ("LOW" if spec["permission"] in ("desktop.read", "system.read", "data.compute") else "HIGH")
        for schema, parameters in (("input_schema", "inputs"), ("output_schema", "outputs")):
            assert tool[schema]["additionalProperties"] is False
            assert set(tool[schema]["properties"]) == set(spec[parameters])
            assert set(tool[schema].get("required", [])) == set(spec[parameters])
        with pytest.raises(AgentError) as error:
            ToolExecutor(None).validate(identifier, {"command": "injected"})
        assert error.value.code in ("INVALID_TOOL_INPUT", "TOOL_UNAVAILABLE")
        if tool["entry"] == "both":
            assert spec["risk"] == "LOW" and spec["check"] == "repeat"
            goal = spec["name"] + ("：甲" if spec["inputs"] else "")
            assert local_goal(goal) == (identifier, {"text": "甲"} if spec["inputs"] else {})
        else:
            assert local_goal(spec["name"]) is None


@pytest.fixture
def executor(tmp_path):
    instance = ToolExecutor(None, workspace=tmp_path / "workspace")
    yield instance
    instance.extensions.close()


def run(executor, tool, **inputs):
    return executor.execute(tool, inputs, str(uuid4()), task_id=str(uuid4()), launch_guard=lambda: None)


def verified(executor, tool, **inputs):
    result = run(executor, tool, **inputs)
    assert result["status"] == "SUCCEEDED" and result["verification_status"] == "UNKNOWN", result
    step = {"tool_id": tool, "input": inputs, "verification": executor.normalize_verification(tool, inputs)}
    check = executor.verify(step, str(uuid4()), baseline=result["output"])
    assert check["verification_status"] == "VERIFIED", check
    assert check["evidence"]["observed"] == result["output"]
    return result["output"]


@pytest.mark.parametrize("tool, value, expected", [
    ("data.json.format", '{"名称":2}', '{\n  "名称": 2\n}'),
    ("data.json.minify", '[ 1, 2 ]', '[1,2]'),
    ("data.csv.to-json", 'a,b\n1,"2,3"', '[{"a": "1", "b": "2,3"}]'),
    ("data.json.to-csv", '[{"a": "1", "b": "2,3"}]', 'a,b\r\n1,"2,3"\r\n'),
    ("data.text.deduplicate", "甲\n乙\n甲", "甲\n乙"),
    ("data.text.sort", "b\na", "a\nb"),
])
def test_literal_data(executor, tool, value, expected):
    assert verified(executor, tool, text=value)["text"] == expected


def test_verification_failures_and_strict_json(executor):
    assert verified(executor, "data.text.stats", text="🌱") == {"characters": 1, "lines": 1, "bytes": 4}
    assert verified(executor, "data.text.sha256", text="abc")["sha256"] == sha256(b"abc").hexdigest()
    assert verified(executor, "verify.json", actual='{"x": 1.0}', expected='{"x":1}')["matches"]
    assert verified(executor, "verify.contains", text="abc", query="bc")["matches"]
    assert verified(executor, "verify.csv-headers", csv="a,b\n1,2", expected="a,b")["matches"]
    assert run(executor, "verify.text", actual="a", expected="A")["verification_status"] == "FAILED"
    assert run(executor, "verify.json", actual="[true]", expected="[1]")["status"] == "FAILED"
    for invalid in ('{"a": 1, "a": 2}', 'NaN', '1e9999', '"' + '\\ud800' + '"'):
        assert run(executor, "data.json.format", text=invalid)["status"] == "FAILED"
    with pytest.raises(AgentError):
        executor.validate("fs.read-text", {"path": "data.txt", "offset": True})


@pytest.mark.parametrize("name", ["../x.txt", "C:/x.txt", "C:file.txt", "//host/share/x", "test:stream",
                                  r"..\x.txt", "NUL.txt", "folder./x", "file. ", "one/../../outside"])
def test_reject_escape_and_windows_aliases(tmp_path, name):
    with pytest.raises(DesktopError):
        Workspace(tmp_path, lambda: None).path(name)


def test_file_operations_recheck_artifacts_without_rewriting(executor):
    verified(executor, "fs.create-directory", path="reports")
    source = "reports/source.txt"
    assert verified(executor, "fs.write-text", destination=source, text="甲\n乙")["bytes"] == 7
    assert run(executor, "fs.write-text", destination=source, text="changed")["status"] == "FAILED"
    assert verified(executor, "fs.list", path=".", offset=0)["items"] == ["reports/"]
    assert verified(executor, "fs.search", path=".", query="SOURCE")["items"] == [source]
    assert verified(executor, "fs.find-text", path=source, query="乙")["lines"] == [2]
    assert verified(executor, "fs.stat", path=source)["bytes"] == 7
    assert verified(executor, "fs.read-text", path=source, offset=2)["text"] == "乙"
    assert verified(executor, "verify.file-text", path=source, expected="甲\n乙")["matches"]
    digest = verified(executor, "fs.hash", path=source)["sha256"]
    assert verified(executor, "verify.file-hash", path=source, expected=digest)["matches"]
    assert verified(executor, "wait.file", path=source)["sha256"] == digest
    assert verified(executor, "wait.file-stable", path=source)["sha256"] == digest
    assert verified(executor, "fs.copy", path=source, destination="copy.txt")["sha256"] == digest
    assert verified(executor, "fs.compare", left=source, right="copy.txt")["equal"]
    assert verified(executor, "fs.move", path="copy.txt", destination="moved.txt")["sha256"] == digest
    root = executor.extensions.root
    assert not (root / "copy.txt").exists()
    os.link(root / source, root / "link.txt")
    assert run(executor, "fs.read-text", path="link.txt", offset=0)["status"] == "FAILED"


def test_authorization_before_write_and_later_changes(executor):
    inputs = {"destination": "new.txt", "text": "original"}
    tool = "fs.write-text"
    rejected = executor.execute(tool, inputs, str(uuid4()))
    assert rejected["error"]["code"] == "AUTHORIZATION_REQUIRED"
    assert not executor.extensions.root.exists()
    baseline = run(executor, tool, **inputs)["output"]
    destination = executor.extensions.root / inputs["destination"]
    destination.write_text("other")
    step = {"tool_id": tool, "input": inputs}
    assert executor.verify(step, str(uuid4()), baseline=baseline)["verification_status"] == "UNKNOWN"
    assert destination.read_text() == "other"
    destination.unlink()
    assert executor.verify(step, str(uuid4()), baseline=baseline)["verification_status"] == "UNKNOWN"
    assert not destination.exists()


def test_documents_open_again_without_formula_injection(executor):
    pytest.importorskip("openpyxl")
    pytest.importorskip("docx")
    from openpyxl import load_workbook
    path = "test.xlsx"
    verified(executor, "excel.write-range", destination=path, sheet="表格", csv="name,count\n=1+1,2")
    book = load_workbook(executor.extensions.root / path)
    assert book.active["A2"].data_type == "s"
    book.close()
    verified(executor, "excel.add-sheet", path=path, sheet="new", destination="more.xlsx")
    assert verified(executor, "excel.list-sheets", path="more.xlsx")["sheets"] == ["表格", "new"]
    assert verified(executor, "excel.read-range", path=path, sheet="表格", range="A1:B2")["csv"] == "name,count\r\n=1+1,2\r\n"
    assert verified(executor, "excel.find", path=path, sheet="表格", query="1+1")["cells"] == ["A2"]
    verified(executor, "word.write", destination="test.docx", text="甲")
    verified(executor, "word.append", path="test.docx", destination="more.docx", text="乙")
    assert verified(executor, "word.read", path="more.docx", offset=0)["text"] == "甲\n乙"


def test_input_events_are_paired_without_sending_anything():
    batch = _key_events({"text": "A🌱"})
    assert len(batch) == 6
    for down, up in zip(batch[::2], batch[1::2]):
        assert down.payload.key.scan == up.payload.key.scan
        assert (down.payload.key.flags, up.payload.key.flags) == (4, 6)
    assert len(_key_events({"keys": "ctrl+a"})) == 4
    with pytest.raises(DesktopError):
        _key_events({"text": "\r"})


def test_task_navigation_rejects_local_schemes_and_credentials():
    assert allowed_address("https://fixture.invalid/search?q=abc")
    assert not allowed_address("file:///test")
    assert not allowed_address("https://user:password@fixture.invalid")
    assert not allowed_address("https://fixture.invalid/page#access_token=fixture")
    assert not allowed_address("https://fixture.invalid/page?api_key=fixture")


def test_uia_projection_uses_worker_and_rejects_stale_target(executor):
    calls = []

    class Worker:
        def submit(self, request_id, operation, arguments):
            calls.append((operation, arguments))
            future = Future()
            future.set_result({"window": {"hwnd": 101, "pid": 7}, "warnings": [], "truncated": False,
                               "root": {"control_type": "Document", "children": []}})
            return future

    executor.extensions.desktop_worker = Worker()
    tool = "desktop.control.summary"
    if unavailable(tool):
        pytest.skip("Windows only")
    assert verified(executor, tool, hwnd=101, pid=7)["counts"] == {"Document": 1}
    assert run(executor, tool, hwnd=101, pid=8)["status"] == "FAILED"
    assert len(calls) == 3 and all(op == "inspect" for op, _ in calls)
