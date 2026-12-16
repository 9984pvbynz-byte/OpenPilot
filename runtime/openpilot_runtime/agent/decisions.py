"""Pure Agent decisions. The controller owns transactions, grants and effects."""

from .planner import verified_checkpoint


class AgentCore:
    def next_action(self, detail):
        task = detail["task"]
        step = detail["steps"][-1] if detail["steps"] else None
        grant = None
        if step and step["status"] == "PREPARED":
            grant = next((a["status"] for a in reversed(detail["authorizations"])
                          if a["authorization_id"] == step["authorization_id"]), None)
        return self.turn(
            auto=task["metadata"].get("agent_mode") == "auto", status=task["status"],
            active=bool(task["active_execution_id"] or task["active_verification_id"]),
            recovery_required=task["recovery_required"], step=step and step["status"], grant=grant,
            condition=bool(step and step["verification"] is not None),
            checkpoint=bool(step and step["status"] == "UNKNOWN" and verified_checkpoint(step)),
        )

    @staticmethod
    def turn(*, auto, status, active, recovery_required, step, grant, condition, checkpoint):
        if (not auto or active or recovery_required
                or status not in ("PLANNING", "AWAITING_CONFIRMATION", "VERIFYING")):
            return "WAIT"
        if step == "PREPARED":
            if grant == "PENDING":
                return "WAIT"
            return "EXECUTE" if grant == "GRANTED" and status != "VERIFYING" else "FAIL"
        if status == "AWAITING_CONFIRMATION":
            return "FAIL"
        if step and condition and status == "VERIFYING":
            return "VERIFY"
        if step in (None, "SUCCEEDED") or (step == "UNKNOWN" and checkpoint):
            return "PLAN"
        return "FAIL"

    @staticmethod
    def control(*, action, status, auto, recovery_required, executing, verifying,
                reading, step, granted, verified):
        if status in ("COMPLETED", "FAILED", "CANCELLED"):
            return "TASK_TERMINAL"
        if action == "resume":
            if status != "PAUSED" or recovery_required or executing or verifying:
                return "RECOVERY_REQUIRED"
            if step == "PREPARED":
                return "PLANNING" if granted else "AWAITING_CONFIRMATION"
            return "VERIFYING" if step and (step == "SUCCEEDED" or verified) else "PLANNING"
        if action == "pause":
            if status == "UNKNOWN" or recovery_required:
                return "RECOVERY_REQUIRED"
            if auto and verifying:
                return "DEFER_PAUSE"
        if executing and not (auto and reading):
            return "UNKNOWN"
        return "PAUSED" if action == "pause" else "CANCELLED"

    @staticmethod
    def verification_target(state, *, continuing, recovering, pause, cancel):
        if state != "VERIFIED":
            return "FAILED" if state == "FAILED" else "UNKNOWN"
        if cancel:
            return "CANCELLED"
        if pause or (continuing and recovering):
            return "PAUSED"
        return "PLANNING" if continuing else "COMPLETED"
