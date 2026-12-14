"""Exact, expiring, single-use grants are checked within execution transactions."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from .contracts import AgentError, Authorization, timestamp
from .storage import fingerprint


def scope_for(step: dict) -> dict:
    return {key: step[key] for key in ("task_id", "step_id", "tool_id", "input", "verification")}


def make_authorization(step: dict, risk: str, *, lifetime_seconds: int = 300) -> dict:
    scope = scope_for(step)
    return Authorization(authorization_id=str(uuid4()), task_id=step["task_id"], step_id=step["step_id"], tool_id=step["tool_id"], action=step["tool_id"], risk_level=risk, requested_scope=scope, granted_scope=scope if risk == "LOW" else None, status="GRANTED" if risk == "LOW" else "PENDING", created_at=timestamp(), expires_at=(datetime.now(UTC) + timedelta(seconds=lifetime_seconds)).isoformat(), decided_at=timestamp() if risk == "LOW" else None).model_dump(mode="json")


def expired(authorization: dict) -> bool:
    return datetime.fromisoformat(authorization["expires_at"]) <= datetime.now(UTC)


def validate_grant(authorization: dict, step: dict) -> None:
    if expired(authorization):
        raise AgentError("AUTHORIZATION_EXPIRED", "This operation authorization has expired.")
    if authorization["status"] != "GRANTED":
        raise AgentError("AUTHORIZATION_REQUIRED", "This exact operation requires a current unused grant.", 403)
    if fingerprint(authorization["requested_scope"]) != fingerprint(scope_for(step)) or fingerprint(authorization["granted_scope"]) != fingerprint(scope_for(step)):
        raise AgentError("AUTHORIZATION_SCOPE_MISMATCH", "The authorized operation parameters do not match.", 403)
