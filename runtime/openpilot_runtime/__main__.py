"""Start the desktop-owned Runtime over an inherited stdin/stdout pipe."""

import asyncio
import json
import logging
import os
import socket
import sys
from threading import Thread
from typing import Annotated, Literal

import uvicorn
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from .app import PROTOCOL_VERSION, create_app

LOGGER = logging.getLogger("openpilot.runtime")
HOST = "127.0.0.1"
MAX_BOOTSTRAP_BYTES = 256


class Bootstrap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: Annotated[str, StringConstraints(strict=True, pattern=r"^[a-f0-9]{64}$")]


class Listening(BaseModel):
    type: Literal["runtime.listening"] = "runtime.listening"
    port: int
    pid: int
    protocolVersion: Literal[1] = PROTOCOL_VERSION


class DesktopServer(uvicorn.Server):
    """Announce readiness after Uvicorn starts serving the prebound socket."""

    announce_failed = False

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and not self.should_exit and sockets:
            try:
                listening = Listening(port=sockets[0].getsockname()[1], pid=os.getpid())
                print(listening.model_dump_json(), flush=True)
            except OSError:
                LOGGER.error("Could not announce readiness to the desktop")
                self.announce_failed = True
                self.should_exit = True


async def serve(token: str) -> int:
    config = uvicorn.Config(
        create_app(token),
        ws="websockets-sansio",
        ws_max_size=4096,
        access_log=False,
        log_config=None,
        proxy_headers=False,
        server_header=False,
        timeout_keep_alive=3,
        timeout_graceful_shutdown=3,
    )
    server = DesktopServer(config)
    loop = asyncio.get_running_loop()
    stdin_fd = sys.stdin.fileno()
    parent_closed = False

    def request_shutdown() -> None:
        nonlocal parent_closed
        parent_closed = True
        LOGGER.info("Desktop pipe closed; stopping Runtime")
        server.should_exit = True

    def watch_parent_pipe() -> None:
        try:
            # There is no further input protocol. EOF also covers an unexpected parent exit.
            os.read(stdin_fd, 1)
        except OSError:
            pass
        try:
            loop.call_soon_threadsafe(request_shutdown)
        except RuntimeError:
            pass  # The event loop may already have closed during a server failure.

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Prevent overlapping binds on Windows.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((HOST, 0))
        Thread(target=watch_parent_pipe, name="desktop-stdin", daemon=True).start()
        await server.serve(sockets=[listener])

    return 0 if (server.started or parent_closed) and not server.announce_failed else 1


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    if sys.stdin.isatty():
        LOGGER.error("Start the Runtime from the OpenPilot desktop application")
        return 2
    try:
        line = sys.stdin.buffer.readline(MAX_BOOTSTRAP_BYTES + 1)
        if len(line) > MAX_BOOTSTRAP_BYTES or not line.endswith(b"\n"):
            LOGGER.error("Invalid or missing desktop bootstrap")
            return 2
        bootstrap = Bootstrap.model_validate_json(line)
    except (OSError, ValidationError):
        LOGGER.error("Invalid or missing desktop bootstrap")
        return 2

    try:
        # The desktop needs the actual PID even when shutdown starts before Uvicorn listens.
        print(json.dumps({"type": "runtime.process", "pid": os.getpid()}), flush=True)
        return asyncio.run(serve(bootstrap.token))
    except OSError as exc:
        LOGGER.error("Runtime transport failed (%s)", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
