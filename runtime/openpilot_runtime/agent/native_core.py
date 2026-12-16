"""Opt-in Rust decisions. Reject a stale or inconsistent DLL, never switch engines mid-task."""

import ctypes
import json
from pathlib import Path
import sys

from .contracts import AgentError
from .decisions import AgentCore

_RELEASE = Path(__file__).resolve().parents[3] / "native/agent-core/target/release"
_LIBRARY = _RELEASE / {
    "win32": "openpilot_agent_core.dll",
    "darwin": "libopenpilot_agent_core.dylib",
}.get(sys.platform, "libopenpilot_agent_core.so")


class NativeAgentCore(AgentCore):
    @staticmethod
    def available():
        return _LIBRARY.is_file()

    def __init__(self):
        try:
            self._decide = ctypes.CDLL(str(_LIBRARY)).openpilot_decide_v1
        except (OSError, AttributeError):
            raise AgentError("AGENT_CORE_UNAVAILABLE", "Build the Rust Agent Core release library.", 503) from None
        self._decide.argtypes = (ctypes.c_char_p, ctypes.c_size_t)
        self._decide.restype = ctypes.c_char_p

    def __enter__(self):
        return self

    def __exit__(self, *_):
        # Never force-unload code while an already submitted call could be returning.
        self._decide = None

    def _call(self, op, fields, expected):
        decide = self._decide
        if decide is None:
            raise AgentError("AGENT_CORE_UNAVAILABLE", "The decision engine is closed.", 503)
        data = json.dumps({"op": op, **fields}, separators=(",", ":"), allow_nan=False).encode("ascii")
        reply = decide(data, len(data))
        if reply != expected.encode("ascii"):
            raise AgentError("AGENT_CORE_INVALID", "The decision engine rejected this transition.", 503)
        return reply.decode("ascii")

    def turn(self, **fields):
        return self._call("turn", fields, super().turn(**fields))

    def control(self, **fields):
        return self._call("control", fields, super().control(**fields))

    def verification_target(self, state, **fields):
        return self._call("verify", {"state": state, **fields}, super().verification_target(state, **fields))
