"""Test-only launcher: exit on EOF but leave a bounded loopback worker alive."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

READY = Path(__file__).with_name("fixture-ready.json")
RELEASE = Path(__file__).with_name("fixture-release")


def worker() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        pending = READY.with_suffix(".tmp")
        pending.write_text(json.dumps({
            "type": "runtime.listening",
            "protocolVersion": 1,
            "pid": os.getpid(),
            "port": listener.getsockname()[1],
        }), encoding="utf-8")
        pending.replace(READY)

        # Never answer the health probe; stop() should abort it. The worker
        # uses only fixture-owned files to release and has its own hard limit.
        deadline = time.monotonic() + 30
        while not RELEASE.exists() and time.monotonic() < deadline:
            time.sleep(0.05)


def launcher() -> int:
    if not sys.stdin.buffer.readline():
        return 24

    # The worker must not keep any supervisor pipe handles open. Use the base
    # interpreter so the worker PID is its real Python PID even on Windows.
    child = subprocess.Popen(
        [sys._base_executable, __file__, "--worker"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and child.poll() is None:
        if READY.exists():
            print(READY.read_text(encoding="utf-8"), flush=True)
            sys.stdin.buffer.read()
            return 23
        time.sleep(0.02)
    return 25


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    else:
        raise SystemExit(launcher())
