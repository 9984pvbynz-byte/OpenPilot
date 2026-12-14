"""Versioned, bounded HTTP contracts for desktop discovery and UIA operations."""

import asyncio
import json
import re
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator
from starlette.responses import JSONResponse

from .desktop_worker import DesktopWorker
from .windows_uia import DesktopError

WINDOWS_LIST_PATH = "/v1/desktop/windows/list"
INSPECT_PATH = "/v1/desktop/inspect"
CAPABILITIES_PATH = "/v1/desktop/control/capabilities"
INVOKE_PATH = "/v1/desktop/control/invoke"
SET_VALUE_PATH = "/v1/desktop/control/set-value"
ACTION_PATHS = frozenset((INVOKE_PATH, SET_VALUE_PATH))
CONTROL_PATHS = frozenset((CAPABILITIES_PATH, *ACTION_PATHS))
DESKTOP_PATHS = frozenset((WINDOWS_LIST_PATH, INSPECT_PATH, *CONTROL_PATHS))
MAX_REQUEST_BYTES = 4096
MAX_CONTROL_REQUEST_BYTES = 16_384
REQUEST_ID_PATTERN = r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$"
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DesktopRequest(StrictModel):
    request_id: Annotated[str, StringConstraints(pattern=REQUEST_ID_PATTERN, min_length=36, max_length=36)]
    timeout_ms: Annotated[int, Field(ge=50, le=10_000)] = 4000


class WindowsList(DesktopRequest):
    title: Title | None = None
    max_windows: Annotated[int, Field(ge=1, le=200)] = 100


class ByTitle(StrictModel):
    title: Title


class ByHandle(StrictModel):
    hwnd: Annotated[int, Field(gt=0, le=2**53 - 1)]
    pid: Annotated[int, Field(gt=0, le=2**32 - 1)]


class Inspect(DesktopRequest):
    target: ByTitle | ByHandle
    max_depth: Annotated[int, Field(ge=0, le=12)] = 6
    max_nodes: Annotated[int, Field(ge=1, le=500)] = 200


class ControlRef(StrictModel):
    runtime_id: Annotated[list[Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]], Field(min_length=1, max_length=32)]


class ControlRequest(DesktopRequest):
    target: ByHandle
    control: ControlRef


def validate_control_text(value: str) -> str:
    if "\0" in value or any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ValueError("Control text must not contain NUL or malformed Unicode.")
    return value


class Verification(StrictModel):
    control: ControlRef
    property: Literal["name", "value", "toggle_state", "expand_collapse_state", "is_enabled"]
    expected: Annotated[str, StringConstraints(max_length=1024)] | bool

    @model_validator(mode="after")
    def expected_matches_property(self) -> "Verification":
        if self.property == "is_enabled":
            if not isinstance(self.expected, bool):
                raise ValueError("is_enabled requires a boolean expectation.")
        elif not isinstance(self.expected, str):
            raise ValueError("This property requires a text expectation.")
        else:
            validate_control_text(self.expected)
            if self.property == "toggle_state" and self.expected not in ("Off", "On", "Indeterminate"):
                raise ValueError("Unknown ToggleState expectation.")
            if self.property == "expand_collapse_state" and self.expected not in ("Collapsed", "Expanded", "PartiallyExpanded", "LeafNode"):
                raise ValueError("Unknown ExpandCollapseState expectation.")
        return self


class Invoke(ControlRequest):
    verification: Verification | None = None


class SetValue(ControlRequest):
    value: Annotated[str, StringConstraints(max_length=1024)]

    _valid_text = field_validator("value")(validate_control_text)


def error_response(
    request_id: str, http_status: int, code: str, message: str, *, work_may_continue: bool = False,
    headers: dict[str, str] | None = None,
    verification_status: Literal["FAILED", "UNKNOWN"] | None = None,
) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message, "work_may_continue": work_may_continue}
    if verification_status is not None:
        error["verification_status"] = verification_status
    return JSONResponse(
        {
            "request_id": request_id,
            "status": "error",
            "data": None,
            "error": error,
        },
        status_code=http_status,
        headers=headers,
    )


def request_id_from(body: Any) -> str:
    if isinstance(body, dict):
        value = body.get("request_id")
        if isinstance(value, str) and len(value) == 36 and re.fullmatch(REQUEST_ID_PATTERN, value):
            return value
    return str(uuid4())


def desktop_router(worker: DesktopWorker) -> APIRouter:
    router = APIRouter()

    async def run(request: Request, model: type[DesktopRequest], operation: str) -> JSONResponse:
        is_action = request.url.path in ACTION_PATHS
        maximum = MAX_CONTROL_REQUEST_BYTES if request.url.path in CONTROL_PATHS else MAX_REQUEST_BYTES

        def failure(request_id: str, status: int, code: str, message: str, *, uncertain: bool = False) -> JSONResponse:
            return error_response(
                request_id, status, code, message, work_may_continue=uncertain,
                verification_status=("UNKNOWN" if uncertain else "FAILED") if is_action else None,
            )

        generated_id = str(uuid4())
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > maximum:
                return failure(generated_id, 413, "PAYLOAD_TOO_LARGE", "Desktop request is too large.")
            raw.extend(chunk)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            return failure(generated_id, 422, "INVALID_REQUEST", "Expected a JSON request object.")
        try:
            data = model.model_validate(body)
        except ValidationError:
            return failure(request_id_from(body), 422, "INVALID_REQUEST", "Desktop request parameters are invalid.")
        if is_action:
            return failure(
                data.request_id, 403, "AUTHORIZATION_REQUIRED",
                "Protected desktop actions require an exact, authorized Agent task step. Use /v1/agent/steps/execute.",
            )
        args = data.model_dump(exclude={"request_id", "timeout_ms"})
        try:
            result = asyncio.wrap_future(worker.submit(data.request_id, operation, args))
        except DesktopError as exc:
            return failure(data.request_id, exc.http_status, exc.code, str(exc), uncertain=exc.uncertain)
        # Waiting must not cancel the thread's Future or release its occupied worker slot.
        done, _ = await asyncio.wait((result,), timeout=data.timeout_ms / 1000)
        if not done:
            return failure(
                data.request_id, 504, "UIA_TIMEOUT",
                "Waiting for Windows UI Automation timed out; the native call may still be running. Read the current state before any further action.",
                uncertain=True,
            )
        outcome = result.result()
        if isinstance(outcome, DesktopError):
            return failure(data.request_id, outcome.http_status, outcome.code, str(outcome), uncertain=outcome.uncertain)
        return JSONResponse({"request_id": data.request_id, "status": "ok", "data": outcome, "error": None})

    @router.post(WINDOWS_LIST_PATH)
    async def list_windows(request: Request) -> JSONResponse:
        return await run(request, WindowsList, "list")

    @router.post(INSPECT_PATH)
    async def inspect_window(request: Request) -> JSONResponse:
        return await run(request, Inspect, "inspect")

    @router.post(CAPABILITIES_PATH)
    async def capabilities(request: Request) -> JSONResponse:
        return await run(request, ControlRequest, "capabilities")

    @router.post(INVOKE_PATH)
    async def invoke(request: Request) -> JSONResponse:
        return await run(request, Invoke, "invoke")

    @router.post(SET_VALUE_PATH)
    async def set_value(request: Request) -> JSONResponse:
        return await run(request, SetValue, "set-value")

    return router
