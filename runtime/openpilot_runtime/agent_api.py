"""Fixed authenticated task commands and durable WebSocket event replay."""

import asyncio
import json
import logging
import os
from pathlib import Path
from collections.abc import Callable
from threading import Lock, Thread
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.responses import JSONResponse

from .agent.contracts import AgentError
from .agent.planner import PlannerModel
from .agent_worker import AgentWorker
from .desktop_worker import DesktopWorker
from .model_provider.storage import ModelStore

LOGGER = logging.getLogger(__name__)
PREFIX = "/v1/agent/"
SUFFIXES = (
    "tasks/create", "tasks/get", "tasks/list", "tasks/events", "tasks/pause", "tasks/resume", "tasks/cancel",
    "tasks/verify", "tasks/recover", "steps/prepare", "steps/execute", "authorizations/list",
    "authorizations/decide", "tools/list",
)
AGENT_PATHS = frozenset(PREFIX + suffix for suffix in SUFFIXES)
MAX_REQUEST_BYTES = 65_536
UUIDText = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$", min_length=36, max_length=36)]


class AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: UUIDText


class TaskRequest(AgentRequest):
    task_id: UUIDText


class CommandRequest(TaskRequest):
    command_id: UUIDText


class CreateRequest(AgentRequest):
    command_id: UUIDText
    mode: Literal["manual", "auto"] = "manual"
    access: Literal["confirm", "full"] = "confirm"
    planner_model: PlannerModel | None = None
    goal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]
    metadata: dict[str, Any] = Field(default_factory=dict)


class ListRequest(AgentRequest):
    limit: Annotated[int, Field(ge=1, le=100)] = 50


class EventsRequest(TaskRequest):
    after_sequence: Annotated[int, Field(ge=0, le=2**53 - 1)] = 0
    limit: Annotated[int, Field(ge=1, le=100)] = 100


class PrepareRequest(CommandRequest):
    tool_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    input: dict[str, Any]
    verification: dict[str, Any] | None = None


class ExecuteRequest(CommandRequest):
    step_id: UUIDText


class DecisionRequest(CommandRequest):
    authorization_id: UUIDText
    decision: Literal["grant", "deny"]


class Subscription(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["task.subscribe", "task.unsubscribe"]
    task_id: UUIDText
    after_sequence: Annotated[int, Field(ge=0, le=2**53 - 1)] = 0


def agent_error(request_id: str, status: int, code: str, message: str = "The Agent request could not be completed.") -> JSONResponse:
    return JSONResponse({"request_id": request_id, "status": "error", "data": None,
                         "error": {"code": code, "message": message}}, status_code=status)


class AgentApi:
    """Share the existing configuration DB. Initialization and all DB I/O are off-loop."""

    def __init__(self, store: Callable[[], ModelStore], desktop_worker: DesktopWorker, *, planner=None):
        self._store = store
        self._planner = planner
        self._desktop_worker = desktop_worker
        self._controller = None
        self._initialize = Lock()
        self._worker = AgentWorker()
        self._closed = False

    def controller(self):
        with self._initialize:
            if self._closed:
                raise AgentError("AGENT_STOPPING", "Agent services are stopping.", 503)
            if self._controller is None:
                from .agent.controller import ExecutionController
                from .agent.storage import AgentStore
                from .agent.tool_executor import ToolExecutor
                # One local choice per controller, never a request parameter or DLL path.
                engine = os.getenv("OPENPILOT_AGENT_CORE", "python")
                core = None
                if engine == "rust":
                    from .agent.native_core import NativeAgentCore
                    core = NativeAgentCore()
                elif engine != "python":
                    raise AgentError("AGENT_CORE_UNAVAILABLE", "Use python or rust for the Agent Core.", 503)
                storage = self._store()
                executor = ToolExecutor(self._desktop_worker, workspace=Path(storage.path).parent / "workspace")
                self._controller = ExecutionController(AgentStore(storage), executor,
                                                       planner=self._planner, core=core, activity=self._desktop_worker.activity)
                LOGGER.info("Agent decision engine=%s", engine)
            return self._controller

    async def call(self, callback: Callable) -> Any:
        # A timed-out HTTP request is not a cancelled or retried command.
        future = asyncio.wrap_future(self._worker.submit(lambda: callback(self.controller())))
        done, _ = await asyncio.wait((future,), timeout=15)
        if not done:
            raise AgentError("AGENT_COMMAND_PENDING", "The command may still be running. Query the task using the same command ID; do not issue a new action.", 504)
        result = future.result()
        if isinstance(result, AgentError):
            raise result
        return result

    def close(self) -> None:
        self._closed = True
        self._worker.close()
        def cleanup():
            with self._initialize:
                if self._controller is not None:
                    self._controller.close()
        Thread(target=cleanup, name="agent-cleanup", daemon=True).start()

    def router(self) -> APIRouter:
        router = APIRouter()

        async def execute(request: Request, model, callback, suffix):
            request_id = str(uuid4())
            raw = bytearray()
            try:
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > MAX_REQUEST_BYTES:
                        return agent_error(request_id, 413, "PAYLOAD_TOO_LARGE")
                    raw.extend(chunk)
                body = json.loads(raw)
                if isinstance(body, dict):
                    try:
                        request_id = AgentRequest.model_validate({"request_id": body.get("request_id")}).request_id
                    except ValidationError:
                        pass
                data = model.model_validate(body)
                result = await self.call(lambda controller: callback(controller, data))
                LOGGER.info("Agent request_id=%s operation=%s result=ok", request_id, suffix)
                return JSONResponse({"request_id": request_id, "status": "ok", "data": result, "error": None})
            except AgentError as error:
                return agent_error(request_id, error.http_status, error.code, str(error))
            except (ValueError, ValidationError, RecursionError, UnicodeError):
                return agent_error(request_id, 422, "INVALID_REQUEST", "Agent request parameters are invalid.")
            except asyncio.CancelledError:
                return agent_error(request_id, 503, "AGENT_STOPPING")
            except Exception:
                return agent_error(request_id, 500, "AGENT_INTERNAL_ERROR")

        actions = (
            ("tasks/create", CreateRequest, lambda c, d: c.create_task(
                d.command_id, d.goal, d.metadata, mode=d.mode, access=d.access, planner_model=d.planner_model)),
            ("tasks/get", TaskRequest, lambda c, d: c.get_task(d.task_id)),
            ("tasks/list", ListRequest, lambda c, d: {"tasks": c.list_tasks(d.limit)}),
            ("tasks/events", EventsRequest, lambda c, d: {"events": c.list_events(d.task_id, d.after_sequence, d.limit)}),
            ("tasks/pause", CommandRequest, lambda c, d: c.pause_task(d.command_id, d.task_id)),
            ("tasks/resume", CommandRequest, lambda c, d: c.resume_task(d.command_id, d.task_id)),
            ("tasks/cancel", CommandRequest, lambda c, d: c.cancel_task(d.command_id, d.task_id)),
            ("tasks/verify", CommandRequest, lambda c, d: c.verify_task(d.command_id, d.task_id)),
            ("tasks/recover", CommandRequest, lambda c, d: c.recover_task(d.command_id, d.task_id)),
            ("steps/prepare", PrepareRequest, lambda c, d: c.prepare_step(d.command_id, d.task_id, d.tool_id, d.input, d.verification)),
            ("steps/execute", ExecuteRequest, lambda c, d: c.execute_step(d.command_id, d.task_id, d.step_id)),
            ("authorizations/list", TaskRequest, lambda c, d: {"authorizations": c.list_authorizations(d.task_id)}),
            ("authorizations/decide", DecisionRequest, lambda c, d: c.decide_authorization(d.command_id, d.task_id, d.authorization_id, d.decision)),
            ("tools/list", AgentRequest, lambda c, d: {"tools": c.list_tools()}),
        )

        def handler_for(model, callback, suffix):
            async def handler(request: Request):
                return await execute(request, model, callback, suffix)
            return handler
        for suffix, model, callback in actions:
            router.add_api_route(PREFIX + suffix, handler_for(model, callback, suffix), methods=["POST"])
        return router

    async def events(self, websocket: WebSocket) -> None:
        """Replay the DB cursor, then poll commits. A failed push never changes stored events.

        One ASGI sender maintains all cursor advancement. Slow sockets are disconnected
        and resume from their last received sequence; no unbounded event queue exists.
        """
        cursors: dict[str, int] = {}
        async def next_message():
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            raw = message.get("text")
            if message["type"] != "websocket.receive" or not isinstance(raw, str):
                raise ValueError("Only text subscription commands are accepted.")
            return raw
        receive = asyncio.create_task(next_message())
        try:
            while True:
                done, _ = await asyncio.wait((receive,), timeout=0.1)
                if done:
                    raw = receive.result()
                    if len(raw.encode("utf-8")) > 4096:
                        await websocket.close(code=1008)
                        return
                    try:
                        command = Subscription.model_validate_json(raw)
                        if command.type == "task.subscribe":
                            if command.task_id not in cursors and len(cursors) >= 8:
                                raise ValueError()
                            detail = await self.call(lambda c: c.get_task(command.task_id))
                            if command.after_sequence > detail["task"]["last_sequence"]:
                                raise ValueError()
                            cursors[command.task_id] = command.after_sequence
                        else:
                            cursors.pop(command.task_id, None)
                    except (AgentError, ValueError, ValidationError):
                        await websocket.close(code=1008)
                        return
                    receive = asyncio.create_task(next_message())
                for task_id, after in tuple(cursors.items()):
                    events = await self.call(lambda c, t=task_id, a=after: c.list_events(t, a, 100))
                    for event in events:
                        if event["task_id"] != task_id or event["sequence"] != cursors[task_id] + 1:
                            await websocket.close(code=1011)
                            return
                        await asyncio.wait_for(websocket.send_json({"type": "task.event", "event": event}), timeout=5)
                        cursors[task_id] = event["sequence"]
        except WebSocketDisconnect:
            pass
        except ValueError:
            await websocket.close(code=1008)
        except (AgentError, asyncio.TimeoutError, RuntimeError):
            try:
                await websocket.close(code=1011)
            except RuntimeError:
                pass
        finally:
            receive.cancel()
            await asyncio.gather(receive, return_exceptions=True)
