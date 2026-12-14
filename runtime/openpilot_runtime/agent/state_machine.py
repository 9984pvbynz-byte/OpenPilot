"""Transitions describe real commands; no model reasoning stages are simulated."""

from .contracts import AgentError

TERMINAL = frozenset(("COMPLETED", "FAILED", "CANCELLED"))
TRANSITIONS = {
    # A manually supplied bounded step bypasses autonomous understanding/analysis.
    "CREATED": {"UNDERSTANDING", "PLANNING", "PAUSED", "CANCELLED", "UNKNOWN"},
    "UNDERSTANDING": {"ANALYZING", "PAUSED", "CANCELLED", "FAILED", "UNKNOWN"},
    "ANALYZING": {"PLANNING", "PAUSED", "CANCELLED", "FAILED", "UNKNOWN"},
    "PLANNING": {"AWAITING_CONFIRMATION", "EXECUTING", "PAUSED", "CANCELLED", "FAILED", "UNKNOWN"},
    "AWAITING_CONFIRMATION": {"EXECUTING", "PAUSED", "CANCELLED", "UNKNOWN"},
    "EXECUTING": {"VERIFYING", "PAUSED", "CANCELLED", "FAILED", "UNKNOWN"},
    "VERIFYING": {"COMPLETED", "FAILED", "UNKNOWN", "PAUSED", "CANCELLED", "PLANNING"},
    "PAUSED": {"EXECUTING", "PLANNING", "AWAITING_CONFIRMATION", "VERIFYING", "CANCELLED", "UNKNOWN"},
    # Recovery is exclusively a new read-only verification command.
    "UNKNOWN": {"VERIFYING", "CANCELLED"},
    "COMPLETED": set(), "FAILED": set(), "CANCELLED": set(),
}


def check_transition(current: str, target: str) -> None:
    if target not in TRANSITIONS.get(current, set()):
        raise AgentError("INVALID_TASK_TRANSITION", f"Task cannot move from {current} to {target}.")
