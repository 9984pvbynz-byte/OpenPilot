"""Bounded UIA handoff and independent readback, without retries or cancellation."""

from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass
import json
import logging
import re
from threading import Lock
from typing import Any, Callable
from uuid import UUID

from pydantic import ValidationError

from ..desktop_api import Verification
from ..desktop_worker import DesktopWorker
from ..windows_uia import DesktopError
from .contracts import AgentError
from .tools import CAPABILITIES, INVOKE, SET_VALUE, ToolRegistry

LOGGER = logging.getLogger(__name__)
_VALIDATION_ID = "00000000-0000-0000-0000-000000000000"


@dataclass
class _Pending:
    future: Future
    tool_id: str
    inputs: dict[str, Any]
    mapper: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    registered: bool = False


def _failure(code: str, *, uncertain: bool = False, executed: bool | None = False, continuing: bool = False) -> dict[str, Any]:
    safe_code = code if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code) else "TOOL_EXECUTION_FAILED"
    return {
        "status": "UNKNOWN" if uncertain else "FAILED", "executed": executed, "output": None,
        "verification_status": "UNKNOWN" if uncertain else "FAILED", "evidence": None,
        "error": {"code": safe_code, "message": "The desktop tool could not establish the requested result."},
        "work_may_continue": continuing,
    }


class ToolExecutor:
    """Controller owns authorization/persistence; this class owns only UIA I/O."""

    def __init__(self, worker: DesktopWorker, registry: ToolRegistry | None = None) -> None:
        self.worker = worker
        self.registry = registry if registry is not None else ToolRegistry()
        self._pending: dict[str, _Pending] = {}
        self._lock = Lock()

    def validate(self, tool_id: str, inputs: Any) -> dict[str, Any]:
        spec = self.registry.spec(tool_id)
        try:
            if not isinstance(inputs, dict) or "request_id" in inputs:
                raise ValueError()
            encoded = json.dumps(inputs, ensure_ascii=True, allow_nan=False)
            if len(encoded) > (16_384 if spec.operation in ("capabilities", "invoke", "set-value") else 4096):
                raise ValueError()
            detached = json.loads(encoded)
            model = spec.request_model.model_validate({**detached, "request_id": _VALIDATION_ID})
            return model.model_dump(mode="json", exclude={"request_id"})
        except (ValidationError, ValueError, TypeError, RecursionError, UnicodeError):
            raise AgentError("INVALID_TOOL_INPUT", "The desktop tool input is invalid.", 422) from None

    def risk_level(self, tool_id: str) -> str:
        return self.registry.get(tool_id).risk_level

    def execute(self, tool_id: str, inputs: dict[str, Any], request_id: str, *,
                on_submitted: Callable[[], None] | None = None) -> dict[str, Any]:
        try:
            normalized = self.validate(tool_id, inputs)
            spec = self.registry.spec(tool_id)
            try:
                if not isinstance(request_id, str) or str(UUID(request_id)) != request_id:
                    raise ValueError()
            except (ValueError, TypeError, AttributeError):
                raise AgentError("INVALID_REQUEST", "A canonical execution request UUID is required.", 422) from None
            arguments = {key: value for key, value in normalized.items() if key != "timeout_ms"}
            try:
                future = self.worker.submit(request_id, spec.operation, arguments)
            except DesktopError as error:
                return _failure(error.code, uncertain=error.uncertain, executed=None if error.uncertain else False,
                                continuing=error.uncertain)
            except Exception:
                return _failure("TOOL_DISPATCH_UNKNOWN", uncertain=spec.action, executed=None if spec.action else False,
                                continuing=spec.action)
        finally:
            # The Controller holds its per-task dispatch lock until this boundary.
            # Release it for every admission outcome, before waiting on native I/O.
            if on_submitted is not None:
                on_submitted()
        try:
            outcome = future.result(timeout=normalized["timeout_ms"] / 1000)
        except TimeoutError:
            if future.done():
                return self._finished(tool_id, normalized, future)
            with self._lock:
                self._pending[request_id] = _Pending(future, tool_id, normalized)
            return _failure("UIA_TIMEOUT", uncertain=True, executed=None, continuing=True)
        except Exception:
            return _failure("TOOL_EXECUTION_FAILED", uncertain=spec.action, executed=None if spec.action else False)
        return self._result(tool_id, normalized, outcome)

    def is_active(self, request_id: str) -> bool:
        with self._lock:
            pending = self._pending.get(request_id)
            return pending is not None and not pending.future.done()

    def on_late_result(self, request_id: str, callback: Callable[[dict[str, Any]], None]) -> bool:
        """Register after persisting timeout; an already finished Future calls immediately."""
        with self._lock:
            pending = self._pending.get(request_id)
            if pending is None or pending.registered:
                return False
            pending.registered = True

        def finished(future: Future) -> None:
            result = self._finished(pending.tool_id, pending.inputs, future)
            if pending.mapper is not None:
                result = pending.mapper(result)
            with self._lock:
                self._pending.pop(request_id, None)
            try:
                callback(result)
            except Exception:
                LOGGER.warning("Could not persist a late desktop tool result")

        pending.future.add_done_callback(finished)
        return True

    def _finished(self, tool_id: str, inputs: dict[str, Any], future: Future) -> dict[str, Any]:
        try:
            return self._result(tool_id, inputs, future.result())
        except Exception:
            action = self.registry.spec(tool_id).action
            return _failure("TOOL_EXECUTION_FAILED", uncertain=action, executed=None if action else False)

    def _result(self, tool_id: str, inputs: dict[str, Any], outcome: Any) -> dict[str, Any]:
        if isinstance(outcome, DesktopError):
            return _failure(outcome.code, uncertain=outcome.uncertain, executed=None if outcome.uncertain else False,
                            continuing=outcome.uncertain)
        try:
            output = self.registry.validate_output(tool_id, outcome)
            if "window" in output and "target" in inputs and "hwnd" in inputs["target"] and any(
                output["window"][key] != inputs["target"][key] for key in ("hwnd", "pid")
            ):
                raise AgentError("INVALID_TOOL_RESPONSE", "The returned window differs from the selected target.")
            action = self.registry.spec(tool_id).action
            if action:
                if output["operation"] != self.registry.spec(tool_id).operation:
                    raise AgentError("INVALID_TOOL_RESPONSE", "The returned operation differs from the request.")
                verification = output["verification_status"]
                if verification == "VERIFIED":
                    expected = {"property": "value", "expected": inputs["value"]} if tool_id == SET_VALUE else inputs.get("verification")
                    if expected is None or output["observed"] != {"property": expected["property"], "value": expected["expected"]}:
                        raise AgentError("INVALID_TOOL_RESPONSE", "The verification differs from the requested condition.")
                return {
                    "status": {"VERIFIED": "SUCCEEDED", "FAILED": "FAILED", "UNKNOWN": "UNKNOWN"}[verification],
                    "executed": output["action_performed"], "output": output,
                    "verification_status": verification,
                    "evidence": {"observed": output["observed"], "diagnostics": output["diagnostics"]},
                    "error": None if verification == "VERIFIED" else {
                        "code": "TOOL_VERIFICATION_FAILED" if verification == "FAILED" else "TOOL_OUTCOME_UNKNOWN",
                        "message": "The desktop action did not establish its verification condition.",
                    }, "work_may_continue": output["work_may_continue"],
                }
            return {"status": "SUCCEEDED", "executed": True, "output": output, "verification_status": "VERIFIED",
                    "evidence": {"fresh": True}, "error": None, "work_may_continue": False}
        except (AgentError, ValueError, TypeError, RecursionError):
            return _failure("INVALID_TOOL_RESPONSE", uncertain=self.registry.spec(tool_id).action,
                            executed=None if self.registry.spec(tool_id).action else False)

    def normalize_verification(self, tool_id: str, inputs: dict[str, Any], verification: Any = None) -> dict[str, Any] | None:
        normalized = self.validate(tool_id, inputs)
        if not self.registry.spec(tool_id).action:
            if verification is not None:
                raise AgentError("UNSUPPORTED_VERIFICATION", "Independent goal verification applies to action steps.", 422)
            return None
        if verification is None:
            if tool_id == SET_VALUE:
                verification = {"control": normalized["control"], "property": "value", "expected": normalized["value"]}
            else:
                verification = normalized.get("verification")
                # Keep the native Invoke capability available without fabricating a
                # supported independent final check for Name/Toggle/Expand state.
                if verification is None or verification["property"] not in ("value", "is_enabled"):
                    return None
        try:
            if not isinstance(verification, dict) or set(verification) - {"target", "control", "property", "expected"}:
                raise ValueError()
            if verification.get("target", normalized["target"]) != normalized["target"]:
                raise ValueError()
            condition = Verification.model_validate({key: value for key, value in verification.items() if key != "target"})
            if condition.property not in ("value", "is_enabled"):
                raise ValueError()
            return {"target": normalized["target"], **condition.model_dump(mode="json")}
        except (ValidationError, ValueError, TypeError):
            raise AgentError("UNSUPPORTED_VERIFICATION", "Use an exact complete Value or Enabled condition in the same window.", 422) from None

    def verify(self, step: Any, request_id: str, *, on_submitted: Callable[[], None] | None = None) -> dict[str, Any]:
        try:
            source = step.model_dump() if hasattr(step, "model_dump") else step
            if not isinstance(source, dict):
                raise AgentError("INVALID_REQUEST", "A prepared task step is required.", 422)
            tool_id, inputs = source.get("tool_id"), source.get("input")
            condition = self.normalize_verification(tool_id, inputs, source.get("verification"))
            if condition is None:
                raise AgentError("UNSUPPORTED_VERIFICATION", "An independent Value or Enabled goal condition is required.", 422)
            normalized = self.validate(tool_id, inputs)
        except Exception:
            if on_submitted is not None:
                on_submitted()
            raise
        result = self.execute(CAPABILITIES, {"target": condition["target"], "control": condition["control"],
                                           "timeout_ms": normalized["timeout_ms"]}, request_id, on_submitted=on_submitted)
        mapper = lambda value: self._readback(value, condition)
        if result["work_may_continue"]:
            with self._lock:
                pending = self._pending.get(request_id)
                if pending is not None:
                    pending.mapper = mapper
        return mapper(result)

    @staticmethod
    def _readback(result: dict[str, Any], condition: dict[str, Any]) -> dict[str, Any]:
        if result["status"] != "SUCCEEDED":
            return {**result, "status": "UNKNOWN", "verification_status": "UNKNOWN"}
        output = result["output"]
        if output["control"]["runtime_id"] != condition["control"]["runtime_id"] or output["is_password"] or (
            condition["property"] == "value" and (output["value_truncated"] or not isinstance(output["current_value"], str))
        ):
            return {**result, **_failure("VERIFICATION_UNAVAILABLE", uncertain=True, executed=True), "output": output}
        observed = output["current_value"] if condition["property"] == "value" else output["is_enabled"]
        matches = type(observed) is type(condition["expected"]) and observed == condition["expected"]
        return {
            **result, "status": "SUCCEEDED" if matches else "FAILED", "verification_status": "VERIFIED" if matches else "FAILED",
            "evidence": {"fresh": True, "target": condition["target"], "control": condition["control"],
                         "property": condition["property"], "expected": condition["expected"], "observed": observed},
            "error": None if matches else {"code": "GOAL_STATE_MISMATCH", "message": "Freshly read control state differs from the goal condition."},
        }
