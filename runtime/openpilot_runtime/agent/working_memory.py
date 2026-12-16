"""Task-local intent and evidence. Never use remembered facts as live UIA references."""

from .contracts import AgentError, FieldIntent
from .tools import LIST


def mismatch():
    return AgentError("PLANNER_PLAN_MISMATCH", "The proposed action does not match the task checklist.", 422)


def _literal_pairs(goal):
    """Recognize only an entire list of identifier=value pairs. Never infer an action."""
    parts = goal.replace("；", ";").split(";")
    if len(parts) < 2:
        return None
    pairs = []
    for part in parts:
        field, sep, value = part.partition("=")
        if not sep or not field.isidentifier():
            return None
        pairs.append((field, value))
    return pairs


def check_plan(detail, tool, plan):
    """Called when accepting the model decision and again in the controller transaction."""
    goal = detail["task"]["goal"]
    literal = _literal_pairs(goal) if not detail["steps"] else None
    if plan is None and literal is None:
        return
    if tool != LIST or detail["steps"] or not isinstance(plan, list) or len(plan) < 2:
        raise mismatch()
    seen = set()
    for item in plan:
        if (not isinstance(item, FieldIntent) or not item.field.strip() or not item.value or item.field in seen
                or item.field not in goal or item.value not in goal or len(item.value) > 1024):
            raise mismatch()
        seen.add(item.field)
    if literal is not None and [(item.field, item.value) for item in plan] != literal:
        raise mismatch()


class WorkingMemory:
    def __init__(self, detail):
        steps = detail["steps"]
        self.plan = steps[0].get("field_plan") if steps else None
        self.literal = bool(self.plan and _literal_pairs(detail["task"]["goal"]))
        self.query = None
        self.window = None
        self.evidence = {}

    @staticmethod
    def identity(window):
        return (window["hwnd"], window["pid"], window["title"])

    def bind_window(self, window):
        # A constraint for fresh observations, never a retained live reference.
        identity = self.identity(window)
        if self.window is not None and self.window != identity:
            raise mismatch()
        self.window = identity

    def next_item(self):
        index = len(self.evidence)
        if not self.plan or index >= len(self.plan):
            raise mismatch()
        return self.plan[index], index + 1 < len(self.plan)

    def field_row(self, rows):
        item, _ = self.next_item()
        field = item["field"]
        # Reject ambiguous labels even if the other match was omitted from the prompt.
        matches = [row for row in rows if field in (row["name"], row["automation_id"])]
        if len(matches) != 1 or not matches[0]["ref"]:
            raise mismatch()
        return matches[0]

    def require_next(self, inputs, continuing, capability, rows, ref):
        item, more = self.next_item()
        row = self.field_row(rows)
        control = capability["control"]
        if (inputs["value"] != item["value"] or continuing != more or row["ref"] != ref
                or self.window != self.identity(capability["window"])
                # At the UIA display limit a longer identity can have the same prefix.
                or any(len(control[key]) >= 256 or row[key] != control[key]
                       for key in ("name", "automation_id"))
                or any(inputs["target"][key] != capability["window"][key] for key in ("hwnd", "pid"))):
            raise mismatch()

    def remember(self, step):
        # The alias resolves only inside this task, to TaskStep.verified_evidence.
        self.evidence[f"e{len(self.evidence) + 1}"] = step["step_id"]

    def project(self, *, reading=False):
        if not self.plan:
            return {"mode": "reading" if reading else "unplanned"}
        return {
            "mode": "fields",
            "verified": [{"field": item["field"], "evidence": ref}
                         for item, ref in zip(self.plan, self.evidence)],
            "pending": self.plan[len(self.evidence):],
        }
