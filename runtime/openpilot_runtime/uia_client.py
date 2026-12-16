"""Configure a private UIA client on the desktop worker's COM thread."""

from typing import Any


def create_client(core: Any, client: Any) -> tuple[Any, bool]:
    """Return the client and whether UIA's own automatic focus change is disabled."""
    try:
        # The legacy CUIAutomation class need not implement IUIAutomation2.
        automation = client.CreateObject(core.CUIAutomation8, interface=core.IUIAutomation2)
    except Exception:
        return client.CreateObject(core.CUIAutomation, interface=core.IUIAutomation), False

    try:
        # A plain Python attribute on a wrapper would not change the COM setting.
        if not hasattr(type(automation), "AutoSetFocus"):
            return automation, False
        automation.AutoSetFocus = False
        actual = automation.AutoSetFocus
    except Exception:
        return automation, False
    # comtypes maps the Win32 BOOL to an int. Missing/invalid readback is unsafe.
    return automation, type(actual) in (int, bool) and actual == 0
