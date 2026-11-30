"""Bounded structured file operations for assigned workspace roots (stdlib only)."""

from __future__ import annotations

import base64
import contextlib
import fnmatch
import json
import os
import secrets
import stat
import sys
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any

Entry = tuple[int, str, tuple[str, ...], bool, int]

FILE_LIMIT = 8 * 1024 * 1024
WIRE_LIMIT = 16 * 1024 * 1024
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def components(root: str, value: str) -> tuple[str, ...]:
    path = PurePosixPath(value or ".")
    if path.is_absolute():
        if path == PurePosixPath("/"):
            return ()
        path = path.relative_to(root)
    if len(path.parts) > 64 or ".." in path.parts or ".cognition" in path.parts:
        raise ValueError("Invalid workspace path")
    return path.parts


@contextlib.contextmanager
def open_directory(root: str, parts: tuple[str, ...], *, create: bool = False) -> Iterator[int]:
    fd = os.open(root, DIRECTORY)
    try:
        for part in parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_bytes(parent: int, name: str) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > FILE_LIMIT:
            raise ValueError("Expected a bounded regular file")
        data = source.read(FILE_LIMIT + 1)
        if len(data) > FILE_LIMIT:
            raise ValueError("File exceeds transfer limit")
        return data


def publish(parent: int, name: str, data: bytes, *, exclusive: bool) -> None:
    if len(data) > FILE_LIMIT:
        raise ValueError("File exceeds transfer limit")
    tmp = ".upload-" + secrets.token_hex(16)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        if exclusive:
            os.link(tmp, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        else:
            os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=parent)


def entries(root: str, base: tuple[str, ...], recursive: bool) -> Iterator[Entry]:
    remaining = 4096

    def walk(parent: int, parts: tuple[str, ...]) -> Iterator[Entry]:
        nonlocal remaining
        with os.scandir(parent) as children:
            for item in children:
                remaining -= 1
                if remaining < 0 or len(parts) > 64:
                    raise ValueError("Directory traversal limit reached")
                if item.name == ".cognition" or item.name.startswith(".upload-"):
                    continue
                info = item.stat(follow_symlinks=False)
                folder = stat.S_ISDIR(info.st_mode)
                if not folder and not stat.S_ISREG(info.st_mode):
                    continue
                location = (*parts, item.name)
                yield parent, item.name, location, folder, info.st_size
                if folder and recursive:
                    child = os.open(item.name, DIRECTORY, dir_fd=parent)
                    try:
                        yield from walk(child, location)
                    finally:
                        os.close(child)

    try:
        with open_directory(root, base) as parent:
            yield from walk(parent, base)
    except NotADirectoryError:
        if not base or not recursive:
            raise
        with open_directory(root, base[:-1]) as parent:
            info = os.stat(base[-1], dir_fd=parent, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                yield parent, base[-1], base, False, info.st_size


def operate(root: str, req: dict[str, Any]) -> dict[str, Any]:
    op = req["op"]
    path = req.get("path") or "."
    parts = components(root, path)
    if op in {"ls", "grep", "glob"}:
        rows = []
        total_bytes = 0
        result_bytes = 0
        pattern = req.get("pattern") or ""
        for parent, name, relative, folder, size in entries(root, parts, op != "ls"):
            display = "/" + "/".join(relative)
            if op == "grep":
                if (
                    folder
                    or size > FILE_LIMIT
                    or (req.get("glob") and not fnmatch.fnmatch(name, req["glob"]))
                ):
                    continue
                total_bytes += size
                if total_bytes > 32 * 1024 * 1024:
                    raise ValueError("Search byte limit reached")
                try:
                    lines = read_bytes(parent, name).decode().splitlines()
                except UnicodeDecodeError:
                    continue
                for index, line in enumerate(lines, 1):
                    if pattern in line:
                        match: dict[str, Any] = {
                            "path": display,
                            "line": index,
                            "text": line[:4096],
                        }
                        window = req.get("context_lines", 0)
                        if not isinstance(window, int) or not 0 <= window <= 32:
                            raise ValueError("Invalid context lines")
                        if window:
                            for label, region in (
                                ("context_before", range(max(1, index - window), index)),
                                (
                                    "context_after",
                                    range(index + 1, min(len(lines), index + window) + 1),
                                ),
                            ):
                                match[label] = [
                                    {"line": n, "text": lines[n - 1][:4096]}
                                    for n in region
                                    if pattern not in lines[n - 1]
                                ]
                        result_bytes += len(json.dumps(match, ensure_ascii=True)) + 2
                        if result_bytes > FILE_LIMIT:
                            raise ValueError("Search result exceeds transfer limit")
                        rows.append(match)
                        if len(rows) >= min(req.get("max_count") or 1000, 1000):
                            return {"matches": rows}
            elif (
                op == "ls"
                or PurePosixPath(display).match(pattern)
                or (pattern.startswith("**/") and PurePosixPath(display).match(pattern[3:]))
            ):
                rows.append(
                    {"path": display + ("/" if folder else ""), "is_dir": folder, "size": size}
                )
        return {"entries" if op == "ls" else "matches": rows}
    if not parts:
        if op == "exists":
            return {"exists": True}
        raise ValueError("Filename required")
    with open_directory(root, parts[:-1], create=op in {"write", "upload"}) as parent:
        name = parts[-1]
        if op == "exists":
            try:
                mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
            except FileNotFoundError:
                return {"exists": False}
            return {"exists": stat.S_ISREG(mode) or stat.S_ISDIR(mode)}
        if op == "upload":
            publish(parent, name, base64.b64decode(req["data"], validate=True), exclusive=False)
            return {"path": path}
        if op == "write":
            publish(parent, name, req["content"].encode(), exclusive=True)
            return {"path": path}
        data = read_bytes(parent, name)
        if op == "download":
            return {"data": base64.b64encode(data).decode()}
        if op == "read":
            try:
                lines = data.decode().splitlines(keepends=True)
            except UnicodeDecodeError:
                return {
                    "file_data": {"encoding": "base64", "content": base64.b64encode(data).decode()}
                }
            offset, limit = req.get("offset", 0), req.get("limit", 2000)
            if offset < 0 or limit <= 0 or (lines and offset >= len(lines)):
                raise ValueError("Invalid line range")
            return {
                "file_data": {
                    "encoding": "utf-8",
                    "content": "".join(lines[offset : offset + limit]),
                }
            }
        if op == "edit":
            old, new, original = req["old"], req["new"], data.decode()
            count = original.count(old)
            if not old or not count or (count > 1 and not req.get("replace_all")):
                raise ValueError("Edit requires an unambiguous match")
            if len(data) + count * (len(new.encode()) - len(old.encode())) > FILE_LIMIT:
                raise ValueError("File exceeds transfer limit")
            publish(parent, name, original.replace(old, new).encode(), exclusive=False)
            return {"path": path, "occurrences": count}
    raise ValueError("Unsupported workspace operation")


if __name__ == "__main__":
    try:
        wire = sys.stdin.buffer.readline(WIRE_LIMIT + 1)
        if len(wire) > WIRE_LIMIT:
            raise ValueError("Request too large")
        result = operate(sys.argv[1], json.loads(wire))
    except FileNotFoundError:
        result = {"error": "file_not_found"}
    except (OSError, ValueError, TypeError, KeyError):
        result = {"error": "invalid_path"}
    print(json.dumps(result, ensure_ascii=True))
