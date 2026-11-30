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
        # Inline Deep Agents edit scripts expand their text as base64. Use the
        # transfer channel when JSON/shell framing could exceed a guest's 64 KiB limit.
        if len(command.encode()) <= 32 * 1024:
            return self.sandbox.execute(command, timeout=timeout)
        script, = self.sandbox.upload_files([(self._transfer_path(), command.encode())])
        if script.error:
            return ExecuteResponse(output="Could not transfer sandbox command", exit_code=-1)
        path = shlex.quote(script.path)
        return self.sandbox.execute(
            f'sh {path}; status=$?; rm -f -- {path}; exit "$status"', timeout=timeout
        )

    def _transfer_path(self) -> str:
        return str(self.root / f".upload-{uuid.uuid4().hex}")

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return self.sandbox.download_files(paths)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        results = []
        for path, data in files:
            staged = self._transfer_path()
            transferred, = self.sandbox.upload_files([(staged, data)])
            error = transferred.error
            if error is None:
                # Install as the guest user. mv replaces a workspace file atomically
                # and also handles the upstream large-edit scratch files in /tmp.
                move = shlex.join(["mv", "-fT", "--", staged, path])
                result = self.execute(f'{move} || {{ rm -f -- {shlex.quote(staged)}; exit 1; }}')
                if result.exit_code != 0:
                    error = "File installation failed or its outcome is unknown."
            results.append(FileUploadResponse(path=path, error=error))
        return results
