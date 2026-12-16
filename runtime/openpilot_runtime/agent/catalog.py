"""Reviewed extension contracts shared with Electron. No plug-in loading."""

import json
import os
import re
from functools import cache
from importlib.util import find_spec
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, create_model

from ..desktop_api import StrictModel


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate catalog key: {key}")
        result[key] = value
    return result


_catalog = json.loads(Path(__file__).with_name("catalog.json").read_text("utf-8"), object_pairs_hook=_unique)
EXTENSIONS = _catalog["tools"]
LOCAL = {item["name"]: tool for tool, item in EXTENSIONS.items() if item["entry"] == "both"}


def timeout_ms(tool):
    return 14000 if tool == "office.export-pdf" else 10000


def local_goal(goal):
    """Only complete, literal standalone requests. Keep their payload local."""
    match = re.fullmatch(r"(?:请|帮我|请帮我)?\s*([^:：\n]+)(?:[:：]([\s\S]*))?", goal.strip())
    if match:
        name, content = match.groups()
        tool = LOCAL.get(name.strip())
        if tool and bool(EXTENSIONS[tool]["inputs"]) == (content is not None):
            return tool, {} if content is None else {"text": content}
    return None


def installed(relative):
    for key in ("ProgramFiles(x86)", "ProgramFiles"):
        if base := os.environ.get(key):
            path = Path(base) / relative
            if path.is_file():
                return path
    return None


def edge_path():
    return installed("Microsoft/Edge/Application/msedge.exe")


def office_path():
    return installed("LibreOffice/program/soffice.com")


@cache
def unavailable(tool):
    item = EXTENSIONS[tool]
    if item["entry"] == "registered":
        return item["reason"]
    domain = tool.partition(".")[0]
    if os.name != "nt" and (domain in ("desktop", "clipboard", "browser") or tool in (
            "system.displays", "wait.window", "wait.window-closed", "wait.foreground")):
        return "需要 Windows 桌面"
    packages = {"vision": "PIL", "excel": "openpyxl", "word": "docx", "pdf": "pypdfium2", "browser": "playwright"}
    required = [packages[domain]] if domain in packages else []
    if tool in ("desktop.screen.capture", "pdf.render-page"):
        required.append("PIL")
    if any(find_spec(module) is None for module in required):
        return "需要安装 Runtime 的 tools 可选依赖并重启"
    if domain == "browser" and edge_path() is None:
        return "需要本机 Microsoft Edge"
    if tool == "office.export-pdf" and office_path() is None:
        return "需要安装 LibreOffice"
    if tool == "vision.ocr":
        try:
            from winrt.windows.media.ocr import OcrEngine
            if not OcrEngine.available_recognizer_languages:
                return "需要 Windows OCR 语言包"
        except (ImportError, OSError, RuntimeError):
            return "需要 Windows 和 tools 可选依赖中的 WinRT 绑定"
    return None


def _field(schema):
    if "enum" in schema:
        return Literal[tuple(schema["enum"])]
    if schema["type"] == "integer":
        return Annotated[int, Field(ge=schema["minimum"], le=schema["maximum"])]
    if schema["type"] == "string":
        return Annotated[str, Field(min_length=schema["minLength"], max_length=schema["maxLength"],
                                    pattern=schema.get("pattern"))]
    return bool


Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
LongText = Annotated[str, Field(max_length=32768)]


class Tab(StrictModel):
    tab: Count
    url: LongText
    title: LongText
    selected: bool


_FIELDS = {name: _field(schema) for name, schema in _catalog["fields"].items()}


@cache
def models(tool, window, control):
    item = EXTENSIONS[tool]
    name = tool.replace(".", "_").replace("-", "_")
    types = dict(_FIELDS, long=LongText, count=Count, number=FiniteFloat, window=window,
                 windows=Annotated[list[window], Field(max_length=200)],
                 controls=Annotated[list[control], Field(max_length=500)],
                 counts=dict[str, Count], strings=Annotated[list[Annotated[str, Field(max_length=4096)]], Field(max_length=256)],
                 numbers=Annotated[list[Count], Field(max_length=256)], tabs=Annotated[list[Tab], Field(max_length=16)])
    inputs = {field: (_FIELDS[kind], ...) for field, kind in item["inputs"].items()}
    outputs = {field: (types[kind], ...) for field, kind in item["outputs"].items()}
    return (create_model(name + "_input", __base__=StrictModel, **inputs),
            create_model(name + "_output", __base__=StrictModel, **outputs))
