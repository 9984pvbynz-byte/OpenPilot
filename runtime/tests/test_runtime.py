import http.client
import json
import secrets
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

RUNTIME_DIR = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-u", "-m", "openpilot_runtime"]
TIMEOUT = 10


@dataclass
class Runtime:
    process: subprocess.Popen[str]
    port: int
    pid: int
    token: str

    @property
    def websocket_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def request(self, path: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=TIMEOUT)
        try:
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()


@contextmanager
def run_runtime() -> Iterator[Runtime]:
    token = secrets.token_hex(32)
    with subprocess.Popen(
        COMMAND, cwd=RUNTIME_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8",
    ) as process:
        assert process.stdin and process.stdout and process.stderr
        startup: Queue[str] = Queue()
        def read_startup() -> None:
            for _ in range(2):
                startup.put(process.stdout.readline())

        Thread(target=read_startup, daemon=True).start()
        try:
            process.stdin.write(json.dumps({"token": token}) + "\n")
            process.stdin.flush()
            try:
                process_line = startup.get(timeout=TIMEOUT)
                line = startup.get(timeout=TIMEOUT)
            except Empty:
                pytest.fail("Runtime did not announce readiness")
            if not line:
                pytest.fail(f"Runtime exited before readiness: {process.stderr.read()}")
            assert token not in process_line + line
            identity = json.loads(process_line)
            ready = json.loads(line)
            assert identity == {"type": "runtime.process", "pid": ready["pid"]}
            assert ready["type"] == "runtime.listening"
            assert ready["protocolVersion"] == 1
            assert 0 < ready["port"] < 65536
            assert ready["pid"] > 0
            yield Runtime(process, ready["port"], ready["pid"], token)
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            try:
                returncode = process.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=TIMEOUT)
                pytest.fail("Runtime did not shut down on stdin EOF")
            logs = process.stderr.read()
            assert token not in logs
            assert returncode == 0, logs


@pytest.fixture(scope="module")
def runtime() -> Iterator[Runtime]:
    with run_runtime() as live:
        yield live


def test_health_requires_bearer_and_docs_are_disabled(runtime: Runtime) -> None:
    assert runtime.request("/health")[0] == 401
    assert runtime.request("/health", {"Authorization": "Bearer wrong"})[0] == 401
    assert runtime.request(f"/health?token={runtime.token}")[0] == 401
    assert runtime.request("/health", runtime.headers) == (200, {"status": "ok", "protocolVersion": 1})
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert runtime.request(path)[0] == 401
        assert runtime.request(path, runtime.headers)[0] == 404


def test_websocket_rejects_missing_and_invalid_bearer(runtime: Runtime) -> None:
    for headers in (None, {"Authorization": "Bearer wrong"}):
        with pytest.raises(InvalidStatus) as denial:
            with connect(runtime.websocket_url, additional_headers=headers, proxy=None, open_timeout=TIMEOUT):
                pytest.fail("Unauthenticated WebSocket was accepted")
        assert denial.value.response.status_code == 403


def test_websocket_sends_ready_and_disallows_client_commands(runtime: Runtime) -> None:
    with connect(runtime.websocket_url, additional_headers=runtime.headers, proxy=None, open_timeout=TIMEOUT) as ws:
        message = json.loads(ws.recv(timeout=TIMEOUT))
        assert message["type"] == "runtime.ready"
        assert message["protocolVersion"] == 1
        assert datetime.fromisoformat(message["timestamp"]).tzinfo == UTC
        ws.send('{"type":"unsupported"}')
        with pytest.raises(ConnectionClosed) as closed:
            ws.recv(timeout=TIMEOUT)
        assert closed.value.rcvd and closed.value.rcvd.code == 1008


def test_processes_use_distinct_ports_and_sessions(runtime: Runtime) -> None:
    with run_runtime() as other:
        assert other.port != runtime.port
        assert other.request("/health", runtime.headers)[0] == 401
        assert runtime.request("/health", other.headers)[0] == 401


def test_parent_pipe_eof_exits_even_with_an_open_websocket() -> None:
    with run_runtime() as runtime:
        assert runtime.process.stdin
        with connect(
            runtime.websocket_url, additional_headers=runtime.headers, proxy=None, open_timeout=TIMEOUT
        ) as ws:
            assert json.loads(ws.recv(timeout=TIMEOUT))["type"] == "runtime.ready"
            runtime.process.stdin.close()
            with pytest.raises(ConnectionClosed) as closed:
                ws.recv(timeout=TIMEOUT)
            assert closed.value.rcvd is not None
            assert runtime.process.wait(timeout=TIMEOUT) == 0
        with pytest.raises(OSError):
            runtime.request("/health", runtime.headers)


@pytest.mark.parametrize("bootstrap", ["", 'not-json\n', '{"token":"do-not-log-this-value"}\n'])
def test_invalid_bootstrap_fails_closed(bootstrap: str) -> None:
    result = subprocess.run(
        COMMAND, cwd=RUNTIME_DIR, input=bootstrap, capture_output=True,
        text=True, encoding="utf-8", timeout=TIMEOUT,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert "Invalid or missing desktop bootstrap" in result.stderr
    assert "do-not-log-this-value" not in result.stderr
