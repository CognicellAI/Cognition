"""Deep Agents file tools over a shell-enabled remote MicroVM."""

from __future__ import annotations

import shlex
import uuid
from pathlib import PurePosixPath

from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
    SandboxBackendProtocol,
)
from deepagents.backends.sandbox import BaseSandbox

# /upload accepts bounded workspace paths. Install the transferred bytes as the
# command user, with exclusive creation for concurrent write_file calls. The
# destination may also be a guest /tmp path supplied by BaseSandbox.edit().
_INSTALL = """import os, shutil, sys
src, dst = sys.argv[1:]
try:
    with open(src, 'rb') as source:
        os.umask(0o077)
        try:
            dest = open(dst, 'xb')
        except FileExistsError:
            sys.exit(17)
        with dest:
            shutil.copyfileobj(source, dest)
finally:
    os.unlink(src)
"""


class MicroVmShellFiles(BaseSandbox):
    """Bind upstream filesystem operations to one already-owned MicroVM."""

    def __init__(self, sandbox: SandboxBackendProtocol, root: str) -> None:
        self.sandbox = sandbox
        self.root = PurePosixPath(root)

    def workspace_path(self, value: str) -> str:
        """Resolve Deep Agents' virtual absolute paths and reusable guest paths."""
        path = PurePosixPath(value)
        if ".." in path.parts or ".cognition" in path.parts:
            raise ValueError("Invalid workspace path")
        if path.is_relative_to(self.root):
            return str(path)
        return str(self.root / value.lstrip("/"))

    @property
    def id(self) -> str:
        return self.sandbox.id

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return self.sandbox.execute(command, timeout=timeout)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return self.sandbox.download_files(paths)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        results = []
        for path, data in files:
            staged = str(self.root / f".upload-{uuid.uuid4().hex}")
            transferred, = self.sandbox.upload_files([(staged, data)])
            error = transferred.error
            if error is None:
                result = self.execute(shlex.join(["python3", "-c", _INSTALL, staged, path]))
                if result.exit_code == 17:
                    error = "File already exists. Use edit_file to modify it."
                elif result.exit_code != 0:
                    error = "File installation failed or its outcome is unknown."
            results.append(FileUploadResponse(path=path, error=error))
        return results
