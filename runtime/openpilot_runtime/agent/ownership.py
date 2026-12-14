"""A process-lifetime OS lock prevents independent Runtimes stealing execution."""

import os
from pathlib import Path
import tempfile

from .contracts import AgentError


class ExecutionOwnership:
    def __init__(self, database_path: str):
        self._file = None
        self.owned = False
        # In-memory stores are independent; each gets a private lock file.
        self._temporary = database_path == ":memory:"
        if self._temporary:
            descriptor, name = tempfile.mkstemp(prefix="openpilot-agent-owner-")
            os.close(descriptor)
            self.path = Path(name)
        else:
            self.path = Path(database_path).resolve().with_name(Path(database_path).name + ".agent.lock")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._file = self.path.open("a+b")
            if self.path.stat().st_size == 0:
                self._file.write(b"0")
                self._file.flush()
            self._file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.owned = True
        except OSError:
            if self._file:
                self._file.close()
                self._file = None

    def require(self):
        if not self.owned:
            raise AgentError("EXECUTION_OWNER_UNAVAILABLE", "Another Runtime owns task execution; history remains readable.", 503)

    def close(self):
        if self._file:
            if self.owned:
                self._file.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            self._file.close()
            self._file = None
        self.owned = False
        if self._temporary:
            self.path.unlink(missing_ok=True)
