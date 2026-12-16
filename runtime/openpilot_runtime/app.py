"""The authenticated HTTP and WebSocket surface."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from secrets import compare_digest
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, WebSocket
from pydantic import BaseModel
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .desktop_api import ACTION_PATHS, DESKTOP_PATHS, desktop_router, error_response
from .desktop_worker import DesktopWorker
from .agent_api import AGENT_PATHS, AgentApi, agent_error
from .model_api import MODEL_PATHS, ModelApi, model_error
from .model_provider.service import ModelProviderService

PROTOCOL_VERSION = 1


class SessionAuth:
    """Require one matching Authorization header on every network request."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.expected = token.encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        values = [value for name, value in scope["headers"] if name == b"authorization"]
        if len(values) == 1:
            scheme, separator, token = values[0].partition(b" ")
            if separator and scheme.lower() == b"bearer" and compare_digest(token, self.expected):
                await self.app(scope, receive, send)
                return

        if scope["type"] == "http":
            headers = {"WWW-Authenticate": "Bearer"}
            if scope["method"] == "POST" and scope["path"] in AGENT_PATHS:
                response = agent_error(str(uuid4()), 401, "UNAUTHORIZED", "Unauthorized.")
                response.headers.update(headers)
            elif scope["method"] == "POST" and scope["path"] in MODEL_PATHS:
                response = model_error(str(uuid4()), 401, "UNAUTHORIZED")
                response.headers.update(headers)
            elif scope["method"] == "POST" and scope["path"] in DESKTOP_PATHS:
                response = error_response(
                    str(uuid4()), 401, "UNAUTHORIZED", "Unauthorized.", headers=headers,
                    verification_status="FAILED" if scope["path"] in ACTION_PATHS else None,
                )
            else:
                response = JSONResponse({"detail": "Unauthorized"}, status_code=401, headers=headers)
            await response(scope, receive, send)
        else:
            await receive()  # Consume the ASGI connect event before denying the upgrade.
            await send({"type": "websocket.close", "code": 1008})


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    protocolVersion: Literal[1] = PROTOCOL_VERSION


class RuntimeReady(BaseModel):
    type: Literal["runtime.ready"] = "runtime.ready"
    protocolVersion: Literal[1] = PROTOCOL_VERSION
    timestamp: datetime


def create_app(token: str, *, desktop_worker: DesktopWorker | None = None,
               model_service: ModelProviderService | None = None, model_adapter=None) -> FastAPI:
    worker = desktop_worker if desktop_worker is not None else DesktopWorker()
    models = ModelApi(model_service, model_adapter)
    # Constructing this service does not open SQLite or touch stored credentials.
    # Both API surfaces share this exact store; migration stays off the event loop.
    shared_store = models.service().store
    agents = AgentApi(lambda: shared_store, worker, planner=models.planner())

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            try:
                agents.close()
                models.close(background=True)
            finally:
                worker.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False, lifespan=lifespan)
    app.add_middleware(SessionAuth, token=token)
    app.include_router(desktop_router(worker))
    app.include_router(models.router())
    app.include_router(agents.router())

    @app.get("/health")
    async def health() -> Health:
        return Health()

    @app.websocket("/ws")
    async def runtime_events(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text(RuntimeReady(timestamp=datetime.now(UTC)).model_dump_json())
        await agents.events(websocket)

    return app
