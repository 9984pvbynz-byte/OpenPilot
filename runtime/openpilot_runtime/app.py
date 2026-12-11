"""The authenticated HTTP and WebSocket surface."""

from datetime import UTC, datetime
from secrets import compare_digest
from typing import Literal

from fastapi import FastAPI, WebSocket
from pydantic import BaseModel
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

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
            response = JSONResponse(
                {"detail": "Unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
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


def create_app(token: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.add_middleware(SessionAuth, token=token)

    @app.get("/health")
    async def health() -> Health:
        return Health()

    @app.websocket("/ws")
    async def runtime_events(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text(RuntimeReady(timestamp=datetime.now(UTC)).model_dump_json())
        if (await websocket.receive())["type"] == "websocket.receive":
            await websocket.close(code=1008)

    return app
