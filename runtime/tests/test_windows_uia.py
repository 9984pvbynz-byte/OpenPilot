from types import SimpleNamespace

import pytest

from openpilot_runtime.windows_uia import DesktopError, WindowsUIA, _TreeReader


class TreeFixture:
    def __init__(self, children, unavailable=()):
        self.children = children
        self.siblings = {
            current: following
            for group in children.values()
            for current, following in zip(group, group[1:])
        }
        self.unavailable = unavailable
        self.metadata_reads = []
        self.ControlTypeNames = {1: "EditControl"}

    def Control(self, *, element):
        self.metadata_reads.append(element)
        if element in self.unavailable:
            raise OSError("provider stopped responding")
        return SimpleNamespace(
            ControlType=1, Name=element, AutomationId=None, ClassName="EDIT",
            BoundingRectangle=SimpleNamespace(left=-50, top=25, right=100, bottom=60),
        )

    def GetFirstChildElement(self, element):
        return next(iter(self.children.get(element, ())), None)

    def GetNextSiblingElement(self, element):
        return self.siblings.get(element)


def test_tree_distinguishes_depth_truncation_from_exact_node_fit():
    fixture = TreeFixture({"root": ("child",), "child": ("grandchild",)})
    limited = _TreeReader(fixture, fixture, max_depth=1, max_nodes=20).read("root")
    assert limited["truncated"] is True
    assert limited["node_count"] == 2
    assert fixture.metadata_reads == ["root", "child"]

    exact = _TreeReader(fixture, fixture, max_depth=2, max_nodes=3).read("root")
    assert exact["truncated"] is False
    assert exact["node_count"] == 3


def test_inaccessible_nodes_are_reported_without_losing_siblings_or_exceeding_budget():
    fixture = TreeFixture({"root": ("missing", "editor", "not visited")}, unavailable={"missing"})
    result = _TreeReader(fixture, fixture, max_depth=8, max_nodes=3).read("root")

    assert fixture.metadata_reads == ["root", "missing", "editor"]
    assert result["warnings"] == [{"code": "CONTROL_UNAVAILABLE", "count": 1}]
    assert result["truncated"] is True
    assert result["node_count"] == 2
    editor, = result["root"]["children"]
    assert editor["name"] == "editor"
    assert editor["automation_id"] == ""
    assert editor["bounds"] == {"left": -50, "top": 25, "right": 100, "bottom": 60, "width": 150, "height": 35}


def test_inaccessible_root_returns_clear_desktop_error():
    fixture = TreeFixture({}, unavailable={"root"})
    with pytest.raises(DesktopError) as error:
        _TreeReader(fixture, fixture, max_depth=8, max_nodes=20).read("root")
    assert error.value.code == "CONTROL_UNAVAILABLE"
    assert error.value.http_status == 422


def test_window_selection_rejects_stale_pid_and_ambiguous_title():
    window = {"title": "Editor", "hwnd": 9, "pid": 20}
    backend = WindowsUIA()
    backend._windows = SimpleNamespace(
        describe=lambda hwnd: window if hwnd == 9 else None,
        find=lambda title, *, exact, limit: [window, {**window, "hwnd": 10}] if title == "Editor" else [],
    )
    assert backend._find_window({"hwnd": 9, "pid": 20}) == window
    for target, code, status in [
        ({"hwnd": 9, "pid": 19}, "WINDOW_NOT_FOUND", 404),
        ({"title": "Other Editor"}, "WINDOW_NOT_FOUND", 404),
        ({"title": "Editor"}, "AMBIGUOUS_WINDOW", 409),
    ]:
        with pytest.raises(DesktopError) as error:
            backend._find_window(target)
        assert (error.value.code, error.value.http_status) == (code, status)
