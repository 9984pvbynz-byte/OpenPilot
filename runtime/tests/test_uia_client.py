"""Exercise UIA client selection without connecting to a desktop."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from openpilot_runtime.uia_client import create_client


CORE = SimpleNamespace(CUIAutomation8=object(), IUIAutomation2=object(),
                       CUIAutomation=object(), IUIAutomation=object())


class FocusClient:
    def __init__(self, mode="normal"):
        self.mode = mode
        self.auto_focus = 1

    @property
    def AutoSetFocus(self):
        if self.mode == "read_error":
            raise OSError
        if self.mode == "invalid":
            return None
        return self.auto_focus

    @AutoSetFocus.setter
    def AutoSetFocus(self, value):
        if self.mode == "write_error":
            raise OSError
        if self.mode != "ignored":
            self.auto_focus = int(value)


def test_disables_auto_focus_on_the_returned_client():
    automation = FocusClient()
    client = Mock()
    client.CreateObject.return_value = automation

    assert create_client(CORE, client) == (automation, True)
    assert automation.AutoSetFocus == 0
    client.CreateObject.assert_called_once_with(CORE.CUIAutomation8, interface=CORE.IUIAutomation2)


@pytest.mark.parametrize("automation", [
    FocusClient("read_error"), FocusClient("write_error"), FocusClient("ignored"),
    FocusClient("invalid"), SimpleNamespace(),
])
def test_unverified_focus_setting_keeps_only_read_access(automation):
    client = Mock()
    client.CreateObject.return_value = automation
    assert create_client(CORE, client) == (automation, False)


def test_legacy_client_is_read_only_and_total_failure_is_not_suppressed():
    client = Mock()
    legacy = object()
    client.CreateObject.side_effect = [OSError(), legacy]
    assert create_client(CORE, client) == (legacy, False)
    assert client.CreateObject.call_args_list == [
        call(CORE.CUIAutomation8, interface=CORE.IUIAutomation2),
        call(CORE.CUIAutomation, interface=CORE.IUIAutomation),
    ]

    client.CreateObject.side_effect = OSError
    with pytest.raises(OSError):
        create_client(CORE, client)
