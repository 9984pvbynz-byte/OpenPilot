"""Fixed desktop tool definitions backed by the existing UIA request contracts."""

from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..desktop_api import ControlRequest, Inspect, Invoke, SetValue, WindowsList
from .contracts import AgentError, ToolDefinition

LIST = "desktop.windows.list"
INSPECT = "desktop.inspect"
CAPABILITIES = "desktop.control.capabilities"
INVOKE = "desktop.control.invoke"
SET_VALUE = "desktop.control.set-value"
PATTERNS = ("InvokePattern", "ValuePattern", "TextPattern", "SelectionPattern", "TogglePattern", "ExpandCollapsePattern")
SafeInt = Annotated[int, Field(ge=-(2**53 - 1), le=2**53 - 1)]
RuntimeId = Annotated[list[Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]], Field(min_length=1, max_length=32)]


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Bounds(_Output):
    left: SafeInt
    top: SafeInt
    right: SafeInt
    bottom: SafeInt
    width: Annotated[int, Field(ge=0, le=2**53 - 1)]
    height: Annotated[int, Field(ge=0, le=2**53 - 1)]


class _Window(_Output):
    hwnd: Annotated[int, Field(gt=0, le=2**53 - 1)]
    pid: Annotated[int, Field(gt=0, le=2**32 - 1)]
    title: Annotated[str, Field(max_length=512)]
    bounds: _Bounds


class _Control(_Output):
    control_type: str
    name: Annotated[str, Field(max_length=256)]
    automation_id: Annotated[str, Field(max_length=256)]
    class_name: Annotated[str, Field(max_length=256)]
    bounds: _Bounds
    children: Annotated[list["_Control"], Field(max_length=500)]
    runtime_id: RuntimeId | None = None


class _ListOutput(_Output):
    windows: Annotated[list[_Window], Field(max_length=200)]
    truncated: bool


class _Warning(_Output):
    code: Literal["CONTROL_UNAVAILABLE"]
    count: Annotated[int, Field(ge=1)]


class _InspectOutput(_Output):
    window: _Window
    root: _Control
    node_count: Annotated[int, Field(ge=1, le=500)]
    truncated: bool
    warnings: Annotated[list[_Warning], Field(max_length=500)]

    @model_validator(mode="after")
    def bounded_tree(self):
        pending, count = [(self.root, 0)], 0
        while pending:
            node, depth = pending.pop()
            count += 1
            if depth > 12 or count > self.node_count or count + len(pending) + len(node.children) > self.node_count:
                raise ValueError("Invalid bounded tree.")
            pending.extend((child, depth + 1) for child in node.children)
        if count != self.node_count:
            raise ValueError("Invalid node count.")
        return self


class _Patterns(_Output):
    InvokePattern: bool | None
    ValuePattern: bool | None
    TextPattern: bool | None
    SelectionPattern: bool | None
    TogglePattern: bool | None
    ExpandCollapsePattern: bool | None


class _PatternError(_Output):
    pattern: Literal["InvokePattern", "ValuePattern", "TextPattern", "SelectionPattern", "TogglePattern", "ExpandCollapsePattern"]
    code: Annotated[str, Field(max_length=64)]


class _CapabilitiesOutput(_Output):
    window: _Window
    control: _Control
    exists: Literal[True]
    patterns: _Patterns
    allowed_operations: Annotated[list[Literal["invoke", "set-value"]], Field(max_length=2)]
    is_enabled: bool
    is_read_only: bool | None
    is_password: bool
    current_value: Annotated[str, Field(max_length=1024)] | None
    value_truncated: bool
    pattern_errors: Annotated[list[_PatternError], Field(max_length=16)]

    @model_validator(mode="after")
    def consistent_capabilities(self):
        if self.control.children or len(set(self.allowed_operations)) != len(self.allowed_operations):
            raise ValueError("Invalid control capability result.")
        if self.is_password and self.current_value is not None:
            raise ValueError("A password value cannot be exposed.")
        for operation in self.allowed_operations:
            if not self.is_enabled or self.is_password or (operation == "invoke" and self.patterns.InvokePattern is not True) or (
                operation == "set-value" and (self.patterns.ValuePattern is not True or self.is_read_only is not False)
            ):
                raise ValueError("Invalid allowed operation.")
        return self


class _Observed(_Output):
    property: Literal["name", "value", "toggle_state", "expand_collapse_state", "is_enabled"]
    value: Annotated[str, Field(max_length=1024)] | bool

    @model_validator(mode="after")
    def matches_property(self):
        if (self.property == "is_enabled") != (type(self.value) is bool):
            raise ValueError("Invalid observed property type.")
        if self.property == "toggle_state" and self.value not in ("Off", "On", "Indeterminate"):
            raise ValueError("Invalid ToggleState.")
        if self.property == "expand_collapse_state" and self.value not in ("Collapsed", "Expanded", "PartiallyExpanded", "LeafNode"):
            raise ValueError("Invalid ExpandCollapseState.")
        return self


class _Diagnostic(_Output):
    code: Annotated[str, Field(max_length=64)]
    message: Annotated[str, Field(max_length=4096)]


class _ActionOutput(_Output):
    operation: Literal["invoke", "set-value"]
    verification_status: Literal["VERIFIED", "FAILED", "UNKNOWN"]
    action_performed: bool | None
    work_may_continue: bool
    observed: _Observed | None
    diagnostics: Annotated[list[_Diagnostic], Field(max_length=32)]

    @model_validator(mode="after")
    def consistent_verification(self):
        if self.verification_status == "VERIFIED" and (
            self.action_performed is not True or self.work_may_continue or self.observed is None
        ):
            raise ValueError("Verification needs actual observation.")
        if self.verification_status == "FAILED" and self.work_may_continue:
            raise ValueError("Ongoing work cannot be a definite failure.")
        return self


@dataclass(frozen=True)
class ToolSpec:
    tool_id: str
    operation: str
    request_model: type[BaseModel]
    output_model: type[BaseModel]
    description: str
    action: bool = False


class ToolRegistry:
    """Only reviewed desktop operations are registered; callers cannot add code."""

    def __init__(self) -> None:
        specifications = (
            ToolSpec(LIST, "list", WindowsList, _ListOutput, "Read visible Windows desktop windows."),
            ToolSpec(INSPECT, "inspect", Inspect, _InspectOutput, "Read a bounded UI Automation control tree."),
            ToolSpec(CAPABILITIES, "capabilities", ControlRequest, _CapabilitiesOutput, "Read current control Patterns and state."),
            ToolSpec(INVOKE, "invoke", Invoke, _ActionOutput, "Invoke exactly one identified control.", True),
            ToolSpec(SET_VALUE, "set-value", SetValue, _ActionOutput, "Set one identified control's complete Value.", True),
        )
        self._specifications = {spec.tool_id: spec for spec in specifications}

    def spec(self, tool_id: str) -> ToolSpec:
        if not isinstance(tool_id, str) or tool_id not in self._specifications:
            raise AgentError("TOOL_NOT_FOUND", "The requested desktop tool is not registered.", 404)
        return self._specifications[tool_id]

    def get(self, tool_id: str) -> ToolDefinition:
        spec = self.spec(tool_id)
        schema = spec.request_model.model_json_schema()
        schema["properties"].pop("request_id", None)
        schema["required"] = [field for field in schema.get("required", []) if field != "request_id"]
        return ToolDefinition(
            tool_id=tool_id, name=tool_id, description=spec.description,
            input_schema=schema, output_schema=spec.output_model.model_json_schema(),
            risk_level="HIGH" if spec.action else "LOW",
            required_permissions=["desktop.control.write"] if spec.action else ["desktop.read"],
            timeout=4000, capabilities=[spec.operation],
            verification_strategy="fresh_complete_value" if tool_id == SET_VALUE else (
                "explicit_fresh_observer" if tool_id == INVOKE else "fresh_observation"
            ),
        )

    def list_definitions(self) -> list[dict[str, Any]]:
        return [self.get(identifier).model_dump(mode="json") for identifier in self._specifications]

    def validate_output(self, tool_id: str, value: Any) -> dict[str, Any]:
        try:
            return self.spec(tool_id).output_model.model_validate(value).model_dump(mode="json")
        except (ValidationError, ValueError, TypeError, RecursionError):
            raise AgentError("INVALID_TOOL_RESPONSE", "The desktop tool returned an invalid response.", 502) from None
