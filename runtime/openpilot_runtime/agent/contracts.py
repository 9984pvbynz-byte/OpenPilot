"""Provider-neutral task, event, tool and authorization contracts."""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..model_provider.contracts import safe_label
from ..text_comparison import MAX_TEXT

TaskStatus = Literal["CREATED", "UNDERSTANDING", "ANALYZING", "PLANNING", "AWAITING_CONFIRMATION", "EXECUTING", "VERIFYING", "COMPLETED", "FAILED", "UNKNOWN", "PAUSED", "CANCELLED"]
VerificationStatus = Literal["VERIFIED", "FAILED", "UNKNOWN"]
ExecutionStatus = Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED", "UNKNOWN"]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "BLOCKED"]
AuthorizationStatus = Literal["PENDING", "GRANTED", "DENIED", "EXPIRED", "CONSUMED", "REVOKED"]


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


def canonical_id(value: str) -> str:
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise AgentError("INVALID_REQUEST", "A canonical UUID is required.", 422) from None
    return value


class AgentError(Exception):
    def __init__(self, code: str, message: str, http_status: int = 409):
        super().__init__(message)
        self.code, self.http_status = code, http_status


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Task(Contract):
    task_id: str
    goal: str
    normalized_goal: str | None = None
    status: TaskStatus = "CREATED"
    current_step_id: str | None = None
    created_at: str
    updated_at: str
    started_at: str | None = None
    completed_at: str | None = None
    error: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    version: int = 1
    last_sequence: int = 0
    recovery_required: bool = False
    active_execution_id: str | None = None
    active_verification_id: str | None = None
    pause_requested: bool = False
    cancel_requested: bool = False


class AgentEvent(Contract):
    event_id: str
    task_id: str
    sequence: int
    type: str
    timestamp: str
    source: str
    data: dict[str, Any]
    correlation_id: str | None = None


class ToolDefinition(Contract):
    tool_id: str
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    risk_level: RiskLevel
    required_permissions: list[str]
    timeout: int
    capabilities: list[str]
    verification_strategy: str
    category: str | None = None
    entry: Literal["manual", "both", "registered"] | None = None
    unavailable_reason: str | None = None


class FieldIntent(Contract):
    """An untrusted request extracted from the goal, never a control or a grant."""
    model_config = ConfigDict(extra="forbid", strict=True)
    field: str
    value: str


class ObservationPlan(Contract):
    """Literal selectors only. A plan never carries a UIA reference or permission."""
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["compare", "read", "locate"]
    titles: list[str]
    control: str | None
    start: int | None

    @model_validator(mode="after")
    def validate_selectors(self):
        count = len(self.titles)
        if (not 1 <= count <= 2 or len(set(self.titles)) != count
                or self.kind == "compare" and count != 2
                or self.kind == "locate" and (count != 1 or self.control is None)
                or (self.kind == "read") != (self.start is not None)
                or self.start is not None and not 0 <= self.start <= MAX_TEXT):
            raise ValueError("Invalid observation plan.")
        for label in [*self.titles, self.control]:
            if label is not None and (not 1 <= len(label) <= 256 or safe_label(label) != label.strip()):
                raise ValueError("Invalid observation selector.")
        return self


class TaskStep(Contract):
    step_id: str
    task_id: str
    tool_id: str
    input: dict[str, Any]
    verification: dict[str, Any] | None = None
    field_plan: list[FieldIntent] | None = None
    observation_plan: ObservationPlan | None = None
    view_expired: bool = Field(default=False, strict=True)
    # Internal planning intent and the controller's independent checkpoint.
    # Neither can be supplied in a desktop tool's arguments.
    continue_after_verify: bool = Field(default=False, strict=True)
    verified_evidence: dict[str, Any] | None = None
    status: Literal["PREPARED", "EXECUTING", "SUCCEEDED", "FAILED", "UNKNOWN", "CANCELLED"] = "PREPARED"
    created_at: str
    execution_id: str | None = None
    authorization_id: str | None = None


class ToolExecution(Contract):
    execution_id: str
    task_id: str
    step_id: str
    tool_id: str
    request_id: str
    status: ExecutionStatus
    executed: bool | None = None
    output: dict[str, Any] | None = None
    verification_status: VerificationStatus = "UNKNOWN"
    evidence: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    started_at: str
    completed_at: str | None = None
    work_may_continue: bool = False


class Authorization(Contract):
    authorization_id: str
    task_id: str
    step_id: str
    tool_id: str
    action: str
    risk_level: RiskLevel
    requested_scope: dict[str, Any]
    granted_scope: dict[str, Any] | None = None
    status: AuthorizationStatus
    created_at: str
    expires_at: str
    decided_at: str | None = None


class TaskDetail(Contract):
    task: Task
    steps: list[TaskStep]
    executions: list[ToolExecution]
    authorizations: list[Authorization]
