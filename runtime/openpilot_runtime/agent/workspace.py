"""Local workspace files. Never follow user links or replace an existing destination."""

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path, PureWindowsPath
import stat
from time import monotonic, sleep
from zipfile import ZipFile

from ..windows_uia import DesktopError

MAX_FILE = 16 * 1024 * 1024
TEXT = {".txt", ".csv", ".md", ".json", ".tsv", ".log"}
DOCUMENTS = {".xlsx", ".docx", ".pdf", ".png", ".jpg", ".jpeg", ".zip"}
PAGE = 128


def reject(code):
    raise DesktopError(code, 422, "Workspace request rejected.")


def _check_node(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or stat.S_ISREG(info.st_mode) and info.st_nlink != 1
            or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
        reject("WORKSPACE_PATH_INVALID")


def digest(data):
    return {"bytes": len(data), "sha256": sha256(data).hexdigest()}


def segment(text, offset):
    if offset > len(text):
        reject("TEXT_RANGE_INVALID")
    return {"text": text[offset:offset + 4096], "truncated": len(text) > offset + 4096}


def page(items, offset=0):
    return {"items": items[offset:offset + PAGE], "truncated": len(items) > offset + PAGE}


def archive(data):
    with ZipFile(BytesIO(data)) as zipped:
        members = zipped.infolist()
        if len(members) > 4096 or sum(item.file_size for item in members) > 32 * 1024 * 1024:
            reject("WORKSPACE_FILE_TOO_LARGE")
        return [item.filename for item in members]


class Workspace:
    def __init__(self, root, guard):
        self.root = root
        self.guard = guard

    def path(self, name):
        relative = PureWindowsPath(name)
        if (relative.anchor or any(part in ("..", "") or part.endswith((" ", "."))
                                   or PureWindowsPath(part).is_reserved()
                                   or any(ch in '<>:"|?*' or ord(ch) < 32 for ch in part)
                                   for part in relative.parts)):
            reject("WORKSPACE_PATH_INVALID")
        current = self.root
        _check_node(current)
        for part in relative.parts:
            current /= part
            _check_node(current)
        if not current.resolve().is_relative_to(self.root.resolve()):
            reject("WORKSPACE_PATH_INVALID")
        return current

    def read(self, name, allowed=None):
        path = self.path(name)
        if allowed and path.suffix.lower() not in allowed:
            reject("WORKSPACE_TYPE_INVALID")
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            reject("WORKSPACE_FILE_TOO_LARGE")
        return data

    def artifact(self, name):
        return {"path": name, **digest(self.read(name))}

    def publish(self, name, data, allowed):
        path = self.path(name)
        if path.suffix.lower() not in allowed:
            reject("WORKSPACE_TYPE_INVALID")
        if len(data) > MAX_FILE:
            reject("WORKSPACE_FILE_TOO_LARGE")
        self.guard()
        self.root.mkdir(exist_ok=True)
        with self.path(name).open("xb") as stream:
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            except OSError:
                reject_uncertain()
        try:
            if self.read(name) == data:
                return {"path": name, **digest(data)}
        except (OSError, DesktopError):
            pass
        reject_uncertain()

    def directories(self, name, query):
        base = self.path(name)
        if base == self.root and not base.exists():
            return []
        pending, result, scanned = [base], [], 0
        while pending:
            for child in pending.pop().iterdir():
                scanned += 1
                if scanned > 4096:
                    reject("WORKSPACE_SCAN_LIMIT")
                _check_node(child)
                directory = child.is_dir()
                if query and directory:
                    pending.append(child)
                if not query or query.casefold() in child.name.casefold():
                    result.append(child.relative_to(self.root).as_posix() + ("/" if directory else ""))
        return sorted(result)

    def readback(self, check, args):
        if check == "directory":
            return {"path": args["path"], "directory": self.path(args["path"]).is_dir()}
        if check == "move" and self.path(args["path"]).exists():
            reject("WORKSPACE_SOURCE_PRESENT")
        return self.artifact(args["destination"])

    def execute(self, tool, args):
        name = args.get("path")
        if tool in ("fs.list", "fs.search"):
            return page(self.directories(name, args.get("query")), args.get("offset", 0))
        if tool == "fs.stat":
            path = self.path(name)
            meta = path.stat()
            return {"directory": path.is_dir(), "bytes": meta.st_size,
                    "modified": datetime.fromtimestamp(meta.st_mtime, timezone.utc).isoformat()}
        if tool == "fs.create-directory":
            path = self.path(name)
            self.guard()
            self.root.mkdir(exist_ok=True)
            path.mkdir()
            return self.readback("directory", args)
        if tool == "fs.write-text":
            return self.publish(args["destination"], args["text"].encode(), TEXT)
        if tool in ("fs.copy", "fs.move"):
            destination = args["destination"]
            source = self.path(name)
            extension = source.suffix.lower()
            data = self.read(name, TEXT | DOCUMENTS)
            if tool == "fs.copy":
                return self.publish(destination, data, {extension})
            target = self.path(destination)
            if target == source or target.suffix.lower() != extension:
                reject("WORKSPACE_TYPE_INVALID")
            self.guard()
            if os.name == "nt":
                source.rename(target)  # On Windows rename fails if target already exists.
            else:
                os.link(source, target)
                try:
                    source.unlink()
                except OSError:
                    reject_uncertain()
            try:
                result = self.readback("move", args)
                if result["sha256"] == digest(data)["sha256"]:
                    return result
            except (DesktopError, OSError):
                pass
            reject_uncertain()
        if tool == "fs.compare":
            left, right = self.read(args["left"]), self.read(args["right"])
            return {"equal": left == right, "left": digest(left)["sha256"], "right": digest(right)["sha256"]}
        if tool in ("wait.file", "wait.file-stable"):
            previous, deadline = None, monotonic() + 4
            while monotonic() < deadline:
                try:
                    current = digest(self.read(name))
                    if tool == "wait.file" or previous == current:
                        return current
                    previous = current
                except FileNotFoundError:
                    previous = None
                sleep(0.25)
            reject("CONDITION_TIMEOUT")
        data = self.read(name)
        if tool == "fs.archive-list":
            return page(archive(data))
        if tool == "fs.hash":
            return digest(data)
        if tool == "verify.file-hash":
            return {"matches": digest(data)["sha256"] == args["expected"]}
        text = data.decode("utf-8-sig")
        if tool == "verify.file-text":
            return {"matches": text == args["expected"]}
        if tool == "fs.read-text":
            return {**segment(text, args["offset"]), "sha256": digest(data)["sha256"]}
        if tool == "fs.find-text":
            lines = []
            for index, line in enumerate(text.splitlines(), 1):
                if args["query"] in line:
                    lines.append(index)
                    if len(lines) > PAGE:
                        break
            return {"lines": lines[:PAGE], "truncated": len(lines) > PAGE}
        reject("TOOL_UNAVAILABLE")


def reject_uncertain():
    raise DesktopError("WORKSPACE_RESULT_UNCERTAIN", 409, "Inspect the destination before continuing.", uncertain=True)
