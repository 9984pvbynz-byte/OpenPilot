"""Interpret a bounded observation intent against fresh task-local UIA evidence."""

from .contracts import ObservationPlan
from .tools import CAPABILITIES, COMPARE, INSPECT, LIST, READ_TEXT
from .working_memory import WorkingMemory, mismatch


def check_observation_plan(detail, tool, query, plan, field_plan):
    if plan is None:
        return
    goal = detail["task"]["goal"]
    if (tool != LIST or detail["steps"] or field_plan is not None
            or not isinstance(plan, ObservationPlan)
            or any(title not in goal or (query or "").casefold() not in title.casefold()
                   for title in plan.titles)
            or plan.control is not None and plan.control not in goal):
        raise mismatch()


class ObservationRoute:
    """Only immutable constraints survive a pause. All refs come from the current view."""

    def __init__(self, detail):
        first = detail["steps"][0]
        self.plan = ObservationPlan.model_validate(first["observation_plan"])
        self.query = first["input"].get("title")
        check_observation_plan({"task": detail["task"], "steps": []}, first["tool_id"], self.query,
                               self.plan, first.get("field_plan"))
        self.goal = detail["task"]["goal"]
        self.windows = ()
        self.controls = {}
        self.digests = {}

    def bind_windows(self, view):
        identities = []
        for title in self.plan.titles:
            rows = [row for row in view.windows.values() if row["title"] == title]
            if view.windows_truncated or len(rows) != 1:
                raise mismatch()
            identities.append(WorkingMemory.identity(rows[0]))
        if (self.windows and self.windows != tuple(identities)
                or len({row[0] for row in identities}) != len(identities)):
            raise mismatch()
        self.windows = tuple(identities)

    def selected_row(self, view):
        label = self.plan.control
        if label is None:
            matches = [row for row in view.control_rows if row["control_type"] in ("EditControl", "DocumentControl")]
        else:
            matches = [row for row in view.control_rows if label in (row["name"], row["automation_id"])]
        if view.controls_truncated or len(matches) != 1 or not matches[0]["ref"]:
            raise mismatch()
        row = matches[0]
        if any(len(row[key]) >= 256 for key in ("name", "automation_id")):
            raise mismatch()
        return row

    def observe(self, view, tool, inputs, output):
        if tool == LIST:
            self.bind_windows(view)
        elif tool in (INSPECT, CAPABILITIES):
            window = view.windows[view.window]
            if WorkingMemory.identity(output["window"]) != WorkingMemory.identity(window):
                raise mismatch()
            row = self.selected_row(view)
            identity = (tuple(view.controls[row["ref"]]["runtime_id"]), row["name"],
                        row["automation_id"], row["control_type"])
            if self.controls.setdefault(window["title"], identity) != identity:
                raise mismatch()
            if tool == CAPABILITIES:
                if (output["is_password"] or any(row[key] != output["control"][key]
                                                for key in ("name", "automation_id", "control_type"))
                        or self.plan.kind != "locate" and not any(
                            source["title"] == window["title"] for source in view.sources.values())):
                    raise mismatch()
        elif tool == READ_TEXT:
            title = inputs["source"]["title"]
            if self.digests.setdefault(title, output["digest"]) != output["digest"]:
                raise mismatch()

    def next_step(self, view):
        """None means a semantic decision is needed, never permission to switch routes."""
        if not view.queries:
            return LIST, {"title": self.query}
        if self.plan.kind == "read" and len(view.sources) > len(view.snapshots):
            return READ_TEXT, {"control": f"s{len(view.sources)}", "start": self.plan.start}
        if self.plan.kind != "locate" and len(view.sources) == len(self.windows):
            if self.plan.kind == "compare":
                return COMPARE, {"control": "s1", "verify_control": "s2"}
            return None
        target = self.windows[0 if self.plan.kind == "locate" else len(view.sources)]
        if not view.window or WorkingMemory.identity(view.windows[view.window]) != target:
            ref = next(ref for ref, row in view.windows.items() if WorkingMemory.identity(row) == target)
            return INSPECT, {"window": ref}
        control = self.selected_row(view)["ref"]
        if control not in view.capabilities:
            return CAPABILITIES, {"control": control}
        return None
