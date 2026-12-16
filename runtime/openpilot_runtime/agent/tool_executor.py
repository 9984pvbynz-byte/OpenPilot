"""Bounded UIA handoff and independent readback, without retries or cancellation."""

from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass
import json
import logging
import re
from threading import Lock
from time import monotonic
from typing import Any, Callable
from uuid import UUID

from pydantic import Field, ValidationError, field_validator, model_validator

from ..desktop_api import StrictModel, Verification, validate_control_text
from ..desktop_worker import DesktopWorker
from ..text_reading import CHUNK_SIZE
from ..windows_uia import DesktopError
from .catalog import EXTENSIONS, timeout_ms, unavailable
from .browser_tools import allowed_address
from .contracts import AgentError
from .extensions import Extensions
from .tools import CAPABILITIES, COMPARE, INVOKE, OPEN_APP, QUOTE_TEXT, READ_TEXT, SET_VALUE, ToolRegistry

LOGGER = logging.getLogger(__name__)
_VALIDATION_ID = "00000000-0000-0000-0000-000000000000"


class _FieldIdentity(StrictModel):
    name: str = Field(max_length=256)
    automation_id: str = Field(max_length=256)
    window_title: str | None = Field(default=None, min_length=1, max_length=512)
    control_type: str | None = Field(default=None, min_length=1, max_length=256)

    _valid_text = field_validator("name", "automation_id")(validate_control_text)

    @model_validator(mode="after")
    def identifiable(self) -> "_FieldIdentity":
        if not self.name.strip() and not self.automation_id.strip():
            raise ValueError("A planned field needs an observable identity.")
        if (self.window_title is None) != (self.control_type is None):
            raise ValueError("A located field needs both the window title and the control type.")
        return self


class _PlannedWrite(Verification):
    field_identity: _FieldIdentity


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

    def __init__(self, worker: DesktopWorker, registry: ToolRegistry | None = None, *, workspace=None) -> None:
        self.worker = worker
        self.extensions = Extensions(worker, workspace)
        self.registry = registry if registry is not None else ToolRegistry()
        self._pending: dict[str, _Pending] = {}
        self._lock = Lock()

    def validate(self, tool_id: str, inputs: Any) -> dict[str, Any]:
        spec = self.registry.spec(tool_id)
        if tool_id in EXTENSIONS and unavailable(tool_id):
            raise AgentError("TOOL_UNAVAILABLE", "This registered tool is unavailable.", 409)
        try:
            if not isinstance(inputs, dict) or "request_id" in inputs:
                raise ValueError()
            if tool_id in EXTENSIONS:
                if len(json.dumps(inputs, ensure_ascii=False, allow_nan=False).encode()) > 60000:
                    raise ValueError()
                checked = spec.request_model.model_validate(inputs).model_dump(mode="json")
                if tool_id == "browser.navigate" and not allowed_address(checked["url"]):
                    raise AgentError("BROWSER_URL_INVALID", "Use a credential-free HTTPS address.", 422)
                for key, value in checked.items():
                    if isinstance(value, str):
                        validate_control_text(value)
                        if not value.strip() and EXTENSIONS[tool_id]["inputs"][key] != "text":
                            raise ValueError()
                return checked
            encoded = json.dumps(inputs, ensure_ascii=True, allow_nan=False)
            # ensure_ascii can use twelve bytes per code point across two titles and the answer.
            limit = 32_768 if tool_id == QUOTE_TEXT else 4096 if spec.operation in ("list", "inspect") else 16_384
            if len(encoded) > limit:
                raise ValueError()
            detached = json.loads(encoded)
            model = spec.request_model.model_validate({**detached, "request_id": _VALIDATION_ID})
            return model.model_dump(mode="json", exclude={"request_id"})
        except (ValidationError, ValueError, TypeError, RecursionError, UnicodeError):
            raise AgentError("INVALID_TOOL_INPUT", "The desktop tool input is invalid.", 422) from None

    def risk_level(self, tool_id: str) -> str:
        return self.registry.get(tool_id).risk_level

    def execute(self, tool_id: str, inputs: dict[str, Any], request_id: str, *,
                on_submitted: Callable[[], None] | None = None,
                task_id: str | None = None,
                launch_guard: Callable[[], None] | None = None,
                precondition: dict[str, Any] | None = None, input_stamp: int | None = None) -> dict[str, Any]:
        return self._dispatch(tool_id, inputs, request_id, on_submitted=on_submitted, task_id=task_id,
                              precondition=precondition, input_stamp=input_stamp, launch_guard=launch_guard, readback=False)

    def _dispatch(self, tool_id: str, inputs: dict[str, Any], request_id: str, *,
                  on_submitted: Callable[[], None] | None, readback: bool,
                  task_id: str | None = None,
                  launch_guard: Callable[[], None] | None = None,
                  precondition: dict[str, Any] | None = None, input_stamp: int | None = None) -> dict[str, Any]:
        try:
            normalized = self.validate(tool_id, inputs)
            spec = self.registry.spec(tool_id)
            operation = spec.operation
            if readback and tool_id not in EXTENSIONS:
                # Independent verification and recovery must never repeat a launch.
                if tool_id == OPEN_APP:
                    operation = "verify-app"
                elif spec.action:
                    return _failure("UNSUPPORTED_VERIFICATION", uncertain=True)
            try:
                if not isinstance(request_id, str) or str(UUID(request_id)) != request_id:
                    raise ValueError()
            except (ValueError, TypeError, AttributeError):
                raise AgentError("INVALID_REQUEST", "A canonical execution request UUID is required.", 422) from None
            arguments = {key: value for key, value in normalized.items() if key != "timeout_ms"}
            timeout = (timeout_ms(tool_id) if tool_id in EXTENSIONS else normalized["timeout_ms"]) / 1000
            deadline = None
            if operation == "open-app":
                if not callable(launch_guard):
                    return _failure("APP_GUARD_UNAVAILABLE")
                deadline = monotonic() + timeout

                # Installed only on this in-process job, after strict input validation.
                # Signature checks and window enumeration may outlive the caller.
                def before_launch(check_input: Callable[[], None] | None = None) -> None:
                    launch_guard()
                    if check_input is not None:
                        check_input()
                    if monotonic() >= deadline:
                        raise DesktopError("APP_LAUNCH_EXPIRED", 409, "The application launch window expired.")

                arguments["before_launch"] = before_launch
            if tool_id not in EXTENSIONS and spec.action and input_stamp is not None:
                # Internal, ephemeral marker. Never accepted from the model or stored in tool input.
                arguments["input_stamp"] = input_stamp
            if tool_id == QUOTE_TEXT:
                # Only the independent source and citation enter the native verification path.
                del arguments["answer"]
            if precondition is not None:
                # Only the controller can supply a baseline, never the tool input.
                # Validate and detach it before releasing the dispatch lock.
                try:
                    if tool_id == SET_VALUE and isinstance(precondition, dict) and "field_identity" in precondition:
                        baseline = _PlannedWrite.model_validate(precondition)
                        if baseline.property != "value" or baseline.control.model_dump() != arguments["control"]:
                            return _failure("PRECONDITION_UNAVAILABLE")
                    else:
                        baseline = Verification.model_validate(precondition)
                except ValidationError:
                    return _failure("PRECONDITION_UNAVAILABLE")
                if tool_id not in (SET_VALUE, INVOKE) or baseline.property not in ("value", "is_enabled"):
                    return _failure("PRECONDITION_UNAVAILABLE")
                arguments["precondition"] = baseline.model_dump(mode="json", exclude_none=True)
            try:
                if tool_id in EXTENSIONS:
                    if not readback and EXTENSIONS[tool_id]["risk"] == "HIGH" and not callable(launch_guard):
                        return _failure("AUTHORIZATION_REQUIRED")
                    future = self.extensions.submit(tool_id, arguments, request_id, task_id=task_id,
                                                    guard=launch_guard, readback=readback, input_stamp=input_stamp)
                else:
                    future = self.worker.submit(request_id, operation, arguments)
            except AgentError as error:
                return _failure(error.code)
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
            outcome = future.result(timeout=timeout if deadline is None else max(0, deadline - monotonic()))
        except TimeoutError:
            if future.done():
                return self._finished(tool_id, normalized, future)
            with self._lock:
                self._pending[request_id] = _Pending(future, tool_id, normalized)
            return _failure("TOOL_TIMEOUT" if tool_id in EXTENSIONS else "UIA_TIMEOUT",
                            uncertain=True, executed=None, continuing=True)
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
        if isinstance(outcome, AgentError):
            return _failure(outcome.code, uncertain=True, executed=None)
        if isinstance(outcome, DesktopError):
            return _failure(outcome.code, uncertain=outcome.uncertain, executed=None if outcome.uncertain else False,
                            continuing=outcome.uncertain)
        try:
            output = self.registry.validate_output(tool_id, outcome)
            if tool_id in EXTENSIONS:
                if output.get("matches") is False or tool_id == "browser.select" and output["selected"] != inputs["value"]:
                    return {**_failure("CONDITION_MISMATCH", executed=True), "output": output,
                            "evidence": {"fresh": True, "observed": output}}
                return {"status": "SUCCEEDED", "executed": True, "output": output,
                        "verification_status": "UNKNOWN", "evidence": {"fresh": True},
                        "error": None, "work_may_continue": False}
            if tool_id == READ_TEXT:
                start = inputs["start"] or max(1, output["length"] - CHUNK_SIZE + 1)
                if output["start"] != start or inputs["digest"] not in (None, output["digest"]):
                    raise AgentError("INVALID_TOOL_RESPONSE", "The segment does not match the selected document.")
            if tool_id == QUOTE_TEXT:
                source = inputs["sources"][inputs["source_index"]]["source"]
                if output["title"] != source["title"] or any(output[k] != inputs[k] for k in ("quote", "quote_start")):
                    raise AgentError("INVALID_TOOL_RESPONSE", "The quotation does not match the selected document.")
            if tool_id == COMPARE and any(output[k]["title"] != inputs[k]["title"] for k in ("left", "right")):
                raise AgentError("INVALID_TOOL_RESPONSE", "The comparison sources differ from the selected windows.")
            if "window" in output and "target" in inputs and "hwnd" in inputs["target"] and any(
                output["window"][key] != inputs["target"][key] for key in ("hwnd", "pid")
            ):
                raise AgentError("INVALID_TOOL_RESPONSE", "The returned window differs from the selected target.")
            if tool_id == OPEN_APP:
                if output["app_id"] != inputs["app_id"]:
                    raise AgentError("INVALID_TOOL_RESPONSE", "The returned application differs from the requested one.")
            elif self.registry.spec(tool_id).action:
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
        if tool_id in EXTENSIONS:
            condition = None if EXTENSIONS[tool_id]["check"] == "observe" else {"property": "tool_output", "tool_id": tool_id}
            if verification is not None and verification != condition:
                raise AgentError("UNSUPPORTED_VERIFICATION", "Only the registered readback is supported.", 422)
            return condition
        if tool_id == OPEN_APP:
            condition = {"property": "app_window", "app_id": normalized["app_id"]}
            if verification is not None and verification != condition:
                raise AgentError("UNSUPPORTED_VERIFICATION", "The original application is required.", 422)
            return condition
        if tool_id == QUOTE_TEXT:
            condition = {"property": "quote_text", **{key: normalized[key] for key in (
                "sources", "source_index", "quote_start", "quote"
            )}}
            if verification is not None and verification != condition:
                raise AgentError("UNSUPPORTED_VERIFICATION", "The original quotation and sources are required.", 422)
            return condition
        if tool_id == COMPARE:
            condition = {"property": "compare_values", "left": normalized["left"], "right": normalized["right"]}
            if verification is not None and verification != condition:
                raise AgentError("UNSUPPORTED_VERIFICATION", "The comparison must use the original sources.", 422)
            return condition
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

    def verify(self, step: Any, request_id: str, *, on_submitted: Callable[[], None] | None = None,
               baseline: dict[str, Any] | None = None) -> dict[str, Any]:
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
        if tool_id in EXTENSIONS:
            if baseline is None:
                if on_submitted:
                    on_submitted()
                return _failure("VERIFICATION_UNAVAILABLE", uncertain=True)
            result = self._dispatch(tool_id, normalized, request_id, on_submitted=on_submitted,
                                    readback=True, task_id=source.get("task_id"))
            mapper = lambda value: self._extension_readback(value, baseline, tool_id)
        elif tool_id in (COMPARE, QUOTE_TEXT, OPEN_APP):
            if tool_id == OPEN_APP:
                try:
                    baseline = self.registry.validate_output(OPEN_APP, baseline)
                    if baseline["app_id"] != normalized["app_id"]:
                        baseline = None
                except AgentError:
                    baseline = None
            if baseline is None:
                if on_submitted is not None:
                    on_submitted()
                missing = {COMPARE: "COMPARISON_UNAVAILABLE", QUOTE_TEXT: "QUOTATION_UNAVAILABLE",
                           OPEN_APP: "APP_WINDOW_UNCONFIRMED"}
                return _failure(missing[tool_id], uncertain=True)
            result = self._dispatch(tool_id, normalized, request_id, on_submitted=on_submitted, readback=True)
            mapper = lambda value: self._snapshot_readback(value, baseline, condition["property"])
        else:
            field_identity = None
            if tool_id == SET_VALUE and baseline is not None:
                try:
                    field_identity = _FieldIdentity.model_validate(baseline).model_dump(exclude_none=True)
                except ValidationError:
                    if on_submitted is not None:
                        on_submitted()
                    return _failure("VERIFICATION_UNAVAILABLE", uncertain=True)
            result = self.execute(CAPABILITIES, {"target": condition["target"], "control": condition["control"],
                                               "timeout_ms": normalized["timeout_ms"]}, request_id, on_submitted=on_submitted)
            mapper = lambda value: self._readback(value, condition, field_identity)
        if result["work_may_continue"]:
            with self._lock:
                pending = self._pending.get(request_id)
                if pending is not None:
                    pending.mapper = mapper
        return mapper(result)

    @staticmethod
    def _extension_readback(result, baseline, tool_id):
        if (result.get("error") or {}).get("code") == "CONDITION_MISMATCH":
            return result
        if result["status"] != "SUCCEEDED":
            return {**result, "status": "UNKNOWN", "verification_status": "UNKNOWN"}
        if result["output"] != baseline or baseline.get("truncated"):
            return _failure("TOOL_OUTPUT_UNCONFIRMED", uncertain=True, executed=True)
        return {**result, "verification_status": "VERIFIED",
                "evidence": {"fresh": True, "property": "tool_output", "tool_id": tool_id, "observed": baseline}}

    @staticmethod
    def _snapshot_readback(result, baseline, prop):
        if result["status"] != "SUCCEEDED":
            return {**result, "status": "UNKNOWN", "verification_status": "UNKNOWN"}
        if result["output"] != baseline:
            changed = {"compare_values": "COMPARISON_CHANGED", "quote_text": "TEXT_CHANGED", "app_window": "APP_WINDOW_CHANGED"}
            return _failure(changed[prop], uncertain=True, executed=True)
        observed = {key: value for key, value in baseline.items() if key != "digests"}
        return {**result, "evidence": {"fresh": True, "property": prop, "observed": observed}}

    @staticmethod
    def _readback(result: dict[str, Any], condition: dict[str, Any], field_identity: dict[str, str] | None = None) -> dict[str, Any]:
        if result["status"] != "SUCCEEDED":
            return {**result, "status": "UNKNOWN", "verification_status": "UNKNOWN"}
        output = result["output"]
        if field_identity is not None:
            current = {**output["control"], "window_title": output["window"]["title"]}
            if (any(current[key] != value for key, value in field_identity.items())
                    or any(output["window"][key] != condition["target"][key] for key in ("hwnd", "pid"))):
                return _failure("VERIFICATION_UNAVAILABLE", uncertain=True, executed=True)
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
