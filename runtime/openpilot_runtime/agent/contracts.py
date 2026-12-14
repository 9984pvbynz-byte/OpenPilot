"""Provider-neutral task, event, tool and authorization contracts."""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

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


class TaskStep(Contract):
    step_id: str
    task_id: str
    tool_id: str
    input: dict[str, Any]
    verification: dict[str, Any] | None = None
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
