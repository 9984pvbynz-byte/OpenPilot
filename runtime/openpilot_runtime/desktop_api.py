"""Versioned HTTP contract for the two read-only desktop capabilities."""

import asyncio
import json
import re
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.responses import JSONResponse

from .desktop_worker import DesktopWorker
from .windows_uia import DesktopError

WINDOWS_LIST_PATH = "/v1/desktop/windows/list"
INSPECT_PATH = "/v1/desktop/inspect"
DESKTOP_PATHS = frozenset((WINDOWS_LIST_PATH, INSPECT_PATH))
MAX_REQUEST_BYTES = 4096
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


def error_response(
    request_id: str, http_status: int, code: str, message: str, *, work_may_continue: bool = False,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        {
            "request_id": request_id,
            "status": "error",
            "data": None,
            "error": {"code": code, "message": message, "work_may_continue": work_may_continue},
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

    async def run(request: Request, model: type[WindowsList] | type[Inspect]) -> JSONResponse:
        generated_id = str(uuid4())
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_REQUEST_BYTES:
                return error_response(generated_id, 413, "PAYLOAD_TOO_LARGE", "Desktop request is too large.")
            raw.extend(chunk)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            return error_response(generated_id, 422, "INVALID_REQUEST", "Expected a JSON request object.")
        try:
            data = model.model_validate(body)
        except ValidationError:
            return error_response(request_id_from(body), 422, "INVALID_REQUEST", "Desktop request parameters are invalid.")
        args = data.model_dump(exclude={"request_id", "timeout_ms"})
        try:
            result = asyncio.wrap_future(worker.submit(data.request_id, "list" if model is WindowsList else "inspect", args))
        except DesktopError as exc:
            return error_response(data.request_id, exc.http_status, exc.code, str(exc))
        # Waiting must not cancel the thread's Future or release its occupied worker slot.
        done, _ = await asyncio.wait((result,), timeout=data.timeout_ms / 1000)
        if not done:
            return error_response(
                data.request_id, 504, "UIA_TIMEOUT",
                "Waiting for desktop discovery timed out; the native call may still be running.",
                work_may_continue=True,
            )
        outcome = result.result()
        if isinstance(outcome, DesktopError):
            return error_response(data.request_id, outcome.http_status, outcome.code, str(outcome))
        return JSONResponse({"request_id": data.request_id, "status": "ok", "data": outcome, "error": None})

    @router.post(WINDOWS_LIST_PATH)
    async def list_windows(request: Request) -> JSONResponse:
        return await run(request, WindowsList)

    @router.post(INSPECT_PATH)
    async def inspect_window(request: Request) -> JSONResponse:
        return await run(request, Inspect)

    return router
