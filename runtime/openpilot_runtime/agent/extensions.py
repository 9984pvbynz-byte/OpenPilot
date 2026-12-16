"""Fixed local dispatch outside the UIA thread and the controller's SQLite lock."""

import json
from pathlib import Path
from time import monotonic

from ..agent_worker import AgentWorker
from ..model_provider.storage import default_data_path
from ..windows_uia import DesktopError
from . import documents, observations
from .browser_tools import BrowserTools
from .catalog import EXTENSIONS, timeout_ms
from .clipboard_tools import clipboard
from .local_data import compute
from .workspace import Workspace, reject
from .window_actions import FOREGROUND, operate


class Extensions:
    def __init__(self, worker, root=None):
        self.desktop_worker = worker
        self.root = Path(root) if root is not None else default_data_path().parent / "workspace"
        self.jobs = AgentWorker(maximum=1)
        self.browser = BrowserTools()

    def close(self):
        self.jobs.close()
        self.browser.close()

    def submit(self, tool, args, request_id, *, task_id, guard, readback, input_stamp):
        deadline = monotonic() + timeout_ms(tool) / 1000

        def check():
            if monotonic() >= deadline:
                reject("TOOL_DEADLINE_EXPIRED")
            if guard:
                guard()

        def execute():
            try:
                files = Workspace(self.root, check)
                if not readback:
                    check()
                if tool in FOREGROUND:
                    output = operate(tool, args, check, input_stamp, readback)
                else:
                    output = self._run(tool, args, files, request_id, task_id, readback)
                encoded = json.dumps(output, ensure_ascii=False, allow_nan=False)
                if "\\u0000" in encoded.replace("\\\\", "") or len(encoded.encode()) > 262144:
                    reject("INVALID_TOOL_RESPONSE")
                return output
            except DesktopError as error:
                return error
            except FileNotFoundError:
                return DesktopError("WORKSPACE_NOT_FOUND", 404, "File not found.")
            except FileExistsError:
                return DesktopError("WORKSPACE_ALREADY_EXISTS", 409, "Destination exists.")
            except (ValueError, KeyError, IndexError, TypeError, RecursionError):
                return DesktopError("TOOL_DATA_INVALID", 422, "Invalid data for this operation.")
            except Exception:
                action = EXTENSIONS[tool]["check"] != "repeat" and tool != "system.time"
                return DesktopError("EXTENSION_FAILED", 409, "The operation failed.", uncertain=action and not readback)

        return self.jobs.submit(execute)

    def _run(self, tool, args, files, request_id, task_id, readback):
        check = EXTENSIONS[tool]["check"]
        if readback and check != "repeat":
            if check in ("artifact", "directory", "move"):
                return files.readback(check, args)
            if check == "clipboard":
                return clipboard(fingerprint=True)
            reject("UNSUPPORTED_VERIFICATION")
        domain = tool.partition(".")[0]
        if EXTENSIONS[tool]["permission"] == "data.compute":
            return compute(tool, args)
        if EXTENSIONS[tool]["permission"].startswith("workspace."):
            return files.execute(tool, args)
        if tool.startswith("desktop.control."):
            return observations.controls(tool, args, self.desktop_worker, request_id)
        if domain == "system" and tool != "system.displays":
            return observations.system(tool)
        if domain == "vision" or tool == "desktop.screen.capture":
            return documents.vision(tool, args, files)
        if domain in ("desktop", "wait") or tool == "system.displays":
            return observations.desktop(tool, args)
        if domain == "clipboard":
            return clipboard(args.get("text"), guard=files.guard)
        if domain == "browser":
            if not task_id:
                reject("BROWSER_TASK_REQUIRED")
            return self.browser.execute(task_id, tool, args, files)
        if domain == "excel":
            return documents.workbook(tool, args, files)
        if domain == "word":
            return documents.document(tool, args, files)
        if domain == "pdf":
            return documents.pdf(tool, args, files)
        if tool == "office.export-pdf":
            return documents.export_pdf(args, files)
        reject("TOOL_UNAVAILABLE")
