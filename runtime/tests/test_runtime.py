import http.client
import json
import secrets
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from uuid import uuid4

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
    log_lines: list[str] = field(default_factory=list)

    @property
    def websocket_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def request(
        self, path: str, headers: dict[str, str] | None = None, *, method: str = "GET", body: str | None = None
    ) -> tuple[int, dict]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=TIMEOUT)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()


@contextmanager
def run_runtime(command: list[str] = COMMAND) -> Iterator[Runtime]:
    token = secrets.token_hex(32)
    with subprocess.Popen(
        command, cwd=RUNTIME_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    ) as process:
        assert process.stdin and process.stdout and process.stderr
        startup: Queue[str] = Queue()
        log_lines: list[str] = []

        def read_logs() -> None:
            # A Windows pipe is small; continuously drain it like Electron Main does.
            # Otherwise larger integration suites can block the Runtime's logger.
            log_lines.extend(process.stderr)

        log_reader = Thread(target=read_logs, daemon=True)
        log_reader.start()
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
                log_reader.join(timeout=TIMEOUT)
                pytest.fail(f"Runtime exited before readiness: {''.join(log_lines)}")
            assert token not in process_line + line
            identity = json.loads(process_line)
            ready = json.loads(line)
            assert identity == {"type": "runtime.process", "pid": ready["pid"]}
            assert ready["type"] == "runtime.listening"
            assert ready["protocolVersion"] == 1
            assert 0 < ready["port"] < 65536
            assert ready["pid"] > 0
            yield Runtime(process, ready["port"], ready["pid"], token, log_lines)
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            try:
                returncode = process.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=TIMEOUT)
                pytest.fail("Runtime did not shut down on stdin EOF")
            log_reader.join(timeout=TIMEOUT)
            logs = "".join(log_lines)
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


DESKTOP_LIST = "/v1/desktop/windows/list"
DESKTOP_INSPECT = "/v1/desktop/inspect"


def desktop_post(runtime: Runtime, path: str, body: dict | str, headers: dict | None = None) -> tuple[int, dict]:
    return runtime.request(
        path,
        {"Content-Type": "application/json", **(runtime.headers if headers is None else headers)},
        method="POST",
        body=body if isinstance(body, str) else json.dumps(body),
    )


@pytest.mark.parametrize("path", [DESKTOP_LIST, DESKTOP_INSPECT])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid"}])
def test_desktop_endpoints_reject_missing_and_wrong_tokens(runtime: Runtime, path: str, headers: dict) -> None:
    http_status, body = desktop_post(runtime, path, {"request_id": str(uuid4())}, headers)
    assert http_status == 401
    assert body["request_id"]
    assert body["status"] == "error" and body["data"] is None
    assert body["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(("path", "arguments"), [
    (DESKTOP_LIST, {"max_windows": 0}),
    (DESKTOP_LIST, {"title": " "}),
    (DESKTOP_LIST, {"timeout_ms": "500"}),
    (DESKTOP_LIST, {"execute": "forbidden"}),
    (DESKTOP_INSPECT, {"target": {"title": "Example", "hwnd": 5, "pid": 7}}),
    (DESKTOP_INSPECT, {"target": {"hwnd": 2}}),
    (DESKTOP_INSPECT, {"target": {"title": "Example"}, "max_depth": 13}),
    (DESKTOP_INSPECT, {"target": {"title": "Example"}, "max_nodes": 501}),
])
def test_desktop_validates_request_limits(runtime: Runtime, path: str, arguments: dict) -> None:
    request_id = str(uuid4())
    http_status, body = desktop_post(runtime, path, {"request_id": request_id, **arguments})
    assert http_status == 422
    assert body["request_id"] == request_id
    assert body["status"] == "error" and body["data"] is None
    assert body["error"]["code"] == "INVALID_REQUEST"


def test_desktop_rejects_invalid_json_and_oversize_bodies(runtime: Runtime) -> None:
    for problem, expected in (("{", (422, "INVALID_REQUEST")), ("x" * 4097, (413, "PAYLOAD_TOO_LARGE"))):
        http_status, body = desktop_post(runtime, DESKTOP_LIST, problem)
        assert (http_status, body["error"]["code"]) == expected
        assert body["status"] == "error" and body["data"] is None


def test_provider_fault_timeout_and_duplicate_do_not_block_http_or_runtime_exit() -> None:
    fixture = RUNTIME_DIR / "tests" / "fixtures" / "blocked_desktop.py"
    with run_runtime([sys.executable, "-u", str(fixture)]) as runtime:
        failure = {"request_id": str(uuid4()), "title": "fail"}
        http_status, body = desktop_post(runtime, DESKTOP_LIST, failure)
        assert http_status == 502
        assert body["error"]["code"] == "UIA_FAILED"
        assert "sensitive provider detail" not in json.dumps(body)

        success = {"request_id": str(uuid4())}
        http_status, body = desktop_post(runtime, DESKTOP_LIST, success)
        assert http_status == 200
        assert body == {"request_id": success["request_id"], "status": "ok",
                        "data": {"windows": [], "truncated": False}, "error": None}
        http_status, body = desktop_post(runtime, DESKTOP_LIST, success)
        assert (http_status, body["error"]["code"]) == (409, "DUPLICATE_REQUEST")

        blocked = {"request_id": str(uuid4()), "title": "block", "timeout_ms": 100}
        http_status, body = desktop_post(runtime, DESKTOP_LIST, blocked)
        assert (http_status, body["error"]["code"]) == (504, "UIA_TIMEOUT")
        assert body["request_id"] == blocked["request_id"]
        assert body["error"]["work_may_continue"] is True

        http_status, body = desktop_post(runtime, DESKTOP_LIST, blocked)
        assert (http_status, body["error"]["code"]) == (409, "DUPLICATE_REQUEST")
        http_status, body = desktop_post(runtime, DESKTOP_LIST, {"request_id": str(uuid4())})
        assert (http_status, body["error"]["code"]) == (503, "UIA_BUSY")
        assert runtime.request("/health", runtime.headers) == (200, {"status": "ok", "protocolVersion": 1})

        assert runtime.process.stdin
        runtime.process.stdin.close()
        assert runtime.process.wait(timeout=5) == 0
        with pytest.raises(OSError):
            runtime.request("/health", runtime.headers)
