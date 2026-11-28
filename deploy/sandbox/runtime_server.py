"""Workspace-scoped HTTP command and file service for the sandbox image."""

import contextlib
import importlib
import os
import secrets
import stat
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

if TYPE_CHECKING or __package__:
    from server.app.execution import sandbox_process, workspace_files
else:
    sandbox_process = importlib.import_module("sandbox_process")
    workspace_files = importlib.import_module("workspace_files")

WORKSPACE = os.environ.get("COGNITION_WORKSPACE_ROOT", "/workspace")
FILE_LIMIT = 8 * 1024 * 1024
OUTPUT_LIMIT = 100_000
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
app = FastAPI()


class BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        remaining = (
            workspace_files.WIRE_LIMIT
            if scope["path"] == "/workspace/files"
            else FILE_LIMIT + 65536
            if scope["path"] == "/upload"
            else 262144
        )

        async def bounded_receive() -> Message:
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413, "Request too large")
            return message

        await self.app(scope, bounded_receive, send)


app.add_middleware(BodyLimit)


class ExecuteRequest(BaseModel):
    command: str = Field(min_length=1, max_length=65536)
    timeout: float = Field(default=300, gt=0, le=3600)


@app.get("/")
async def health_check() -> dict[str, str]:
    return {"status": "ok", "workspace": WORKSPACE}


@app.post("/execute")
async def execute_command(request: ExecuteRequest) -> dict[str, Any]:
    return await sandbox_process.run_command(
        ["sh", "-c", request.command], WORKSPACE, request.timeout, OUTPUT_LIMIT
    )


def parts(path: str) -> tuple[str, ...]:
    value = PurePosixPath(path)
    if value.is_absolute():
        try:
            value = value.relative_to(WORKSPACE)
        except ValueError:
            raise HTTPException(400, "Outside workspace") from None
    if ".." in value.parts or "\x00" in path or "\\" in path or ".cognition" in value.parts:
        raise HTTPException(400, "Invalid workspace path")
    return value.parts


@contextlib.contextmanager
def directory(components: tuple[str, ...], create: bool = False) -> Iterator[int]:
    fd = os.open(WORKSPACE, DIRECTORY)
    try:
        for component in components:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(component, mode=0o700, dir_fd=fd)
            child = os.open(component, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@app.exception_handler(OSError)
async def unavailable(request: Request, exc: OSError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Workspace entry unavailable"})


@app.post("/upload")
async def upload_file(file: UploadFile = File(...)) -> dict[str, str]:
    path = parts(file.filename or "")
    if not path:
        raise HTTPException(400, "Filename required")
    with directory(path[:-1], create=True) as parent:
        tmp = ".upload-" + secrets.token_hex(16)
        fd = os.open(
            tmp, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600, dir_fd=parent
        )
        try:
            with os.fdopen(fd, "wb") as out:
                while chunk := await file.read(65536):
                    if out.tell() + len(chunk) > FILE_LIMIT:
                        raise HTTPException(413, "File too large")
                    out.write(chunk)
            os.replace(tmp, path[-1], src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp, dir_fd=parent)
    return {"message": "Uploaded"}


@app.get("/download/{encoded_path:path}")
def download_file(encoded_path: str) -> Response:
    path = parts(encoded_path)
    if not path:
        raise HTTPException(400, "Filename required")
    with directory(path[:-1]) as parent:
        fd = os.open(path[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise HTTPException(404, "Regular file required")
            if info.st_size > FILE_LIMIT:
                raise HTTPException(413, "File too large")
            with os.fdopen(fd, "rb", closefd=False) as src:
                data = src.read(FILE_LIMIT + 1)
            if len(data) > FILE_LIMIT:
                raise HTTPException(413, "File too large")
            return Response(data, media_type="application/octet-stream")
        finally:
            os.close(fd)


@app.get("/list/{encoded_path:path}")
def list_files(encoded_path: str) -> list[dict[str, Any]]:
    with directory(parts(encoded_path)) as parent, os.scandir(parent) as entries:
        rows: list[dict[str, Any]] = []
        for entry in entries:
            if entry.name == ".cognition" or entry.is_symlink():
                continue
            if len(rows) >= 4096:
                raise HTTPException(413, "Directory too large")
            info = entry.stat(follow_symlinks=False)
            rows.append(
                {
                    "name": entry.name,
                    "size": info.st_size,
                    "mod_time": info.st_mtime,
                    "type": "directory" if stat.S_ISDIR(info.st_mode) else "file",
                }
            )
    return rows


@app.get("/exists/{encoded_path:path}")
def exists(encoded_path: str) -> dict[str, Any]:
    path = parts(encoded_path)
    try:
        with directory(path[:-1]) as parent:
            mode = os.stat(path[-1] if path else ".", dir_fd=parent, follow_symlinks=False).st_mode
            found = stat.S_ISDIR(mode) or stat.S_ISREG(mode)
    except (FileNotFoundError, NotADirectoryError):
        found = False
    return {"path": encoded_path, "exists": found}


@app.post("/workspace/files")
def workspace_operation(request: dict[str, Any]) -> dict[str, Any]:
    try:
        return workspace_files.operate(WORKSPACE, request)
    except FileNotFoundError:
        return {"error": "file_not_found"}
    except (OSError, ValueError, TypeError, KeyError):
        return {"error": "invalid_path"}
