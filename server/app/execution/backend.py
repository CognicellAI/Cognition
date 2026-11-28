"""Execution backend implementations for Cognition.

Provides Docker container execution with kernel-level isolation.
This module has been refactored to use deepagents' SandboxBackendProtocol directly.

Layer: 3 (Execution)
"""

from __future__ import annotations

import base64
import inspect
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from server.app.execution import workspace_files


@dataclass
class ExecutionResult:
    """Result of command execution.

    Attributes:
        output: Combined stdout and stderr
        exit_code: Process exit code (0 for success)
        truncated: Whether output was truncated
    """

    output: str
    exit_code: int
    truncated: bool = False


class DockerExecutionBackend:
    """Docker container execution backend.

    Provides isolated execution environment using Docker containers.
    Each session gets its own container with:
    - Kernel-level isolation via namespaces
    - Resource limits (CPU, memory)
    - Network isolation (configurable)
    - Volume mounting for workspace persistence

    This backend is suitable for production and semi-trusted code.
    """

    def __init__(
        self,
        root_dir: str | Path,
        sandbox_id: str | None = None,
        image: str = "cognition-sandbox:latest",
        network_mode: str = "none",
        memory_limit: str = "512m",
        cpu_limit: float = 1.0,
        host_workspace: str = "",
        workspace_root: str = "/workspace",
    ):
        """Initialize Docker execution backend.

        Args:
            root_dir: Workspace directory (container-internal path for file ops)
            sandbox_id: Unique identifier for this container
            image: Docker image name
            network_mode: Docker network mode ("none", "bridge", etc.)
            memory_limit: Memory limit (e.g., "512m", "1g")
            cpu_limit: CPU core limit
            host_workspace: Host filesystem path for Docker volume mount.
                If empty, root_dir is used (assumes local execution).
                Required when Cognition itself runs in a container
                and spawns sibling sandbox containers.
        """
        self.root_dir = Path(root_dir).resolve()
        self.sandbox_id = sandbox_id or f"docker-{id(self)}"
        self.image = image
        self.network_mode = network_mode
        self.memory_limit = memory_limit
        self.cpu_limit = cpu_limit
        self.host_workspace = host_workspace or str(self.root_dir)
        self.workspace_root = workspace_root.rstrip("/") or "/"
        self._container: Any = None
        self._assignment = uuid4().hex
        self._retired = False
        self._container_lock = threading.RLock()

    def _ensure_container(self) -> None:
        """Ensure container is running."""

        with self._container_lock:
            self._start_container()

    def _start_container(self) -> None:
        from docker.client import DockerClient  # type: ignore[import-not-found]

        if self._retired:
            raise RuntimeError("Docker assignment retired")
        if self._container is None:
            client = DockerClient.from_env()
            container_name = f"cognition-{self._assignment}"

            # Create and start new container with security hardening:
            # - cap_drop=ALL: Remove all Linux capabilities
            # - security_opt=no-new-privileges: Prevent privilege escalation
            # - read_only=True: Read-only root filesystem
            # - tmpfs /tmp: Writable temp directory on tmpfs
            self._container = client.containers.run(
                self.image,
                name=container_name,
                detach=True,
                network_mode=self.network_mode,
                mem_limit=self.memory_limit,
                cpu_quota=int(self.cpu_limit * 100000),
                volumes={self.host_workspace: {"bind": self.workspace_root, "mode": "rw"}},
                working_dir=self.workspace_root,
                environment={"COGNITION_WORKSPACE_ROOT": self.workspace_root},
                stdin_open=True,
                tty=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                read_only=True,
                tmpfs={"/tmp": "size=64m", "/home": "size=16m"},
                labels={"cognition.sandbox.id": self.sandbox_id, "cognition.managed": "true"},
            )

    def execute(self, command: str, timeout: float | None = 300.0) -> ExecutionResult:
        """Execute command in Docker container."""
        return self._execute_command(["sh", "-c", command], timeout=timeout)

    def execute_argv(
        self,
        command: list[str],
        timeout: float | None = 300.0,
    ) -> ExecutionResult:
        """Execute a fixed argv without invoking a shell."""
        return self._execute_command(command, timeout=timeout)

    def _execute_command(
        self,
        command: list[str],
        *,
        timeout: float | None,
    ) -> ExecutionResult:
        """Execute an argv in the container and normalize its response."""
        deadline = 300 if timeout is None else timeout
        if not 0 < deadline <= 3600:
            raise ValueError("Command deadline must be within 3600 seconds")
        self._ensure_container()
        container = self._container

        def run() -> ExecutionResult:
            api = container.client.api
            exec_id = api.exec_create(container.id, command, workdir=self.workspace_root)["Id"]
            data = bytearray()
            truncated = False
            for chunk in api.exec_start(exec_id, stream=True):
                space = 100_000 - len(data)
                data.extend(chunk[:space])
                truncated |= len(chunk) > space
            status = api.exec_inspect(exec_id)
            if status["Running"] or status["ExitCode"] is None:
                raise RuntimeError("Command exit unavailable")
            return ExecutionResult(data.decode(errors="replace"), status["ExitCode"], truncated)

        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(run)
        try:
            return future.result(timeout=deadline)
        except TimeoutError:
            self._retired = True
            self.terminate()
            return ExecutionResult("Command deadline exceeded", 124)
        except Exception:
            self._retired = True
            self.terminate()
            raise RuntimeError("Docker command outcome unavailable") from None
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _file_operation(self, op: str, path: str, **params: Any) -> dict:
        """Send bounded JSON over the exec stdin socket to the assigned container."""
        from docker.utils.socket import frames_iter  # type: ignore[import-not-found]

        self._ensure_container()
        container = self._container
        wire = json.dumps({"op": op, "path": path, **params}).encode() + b"\n"
        if len(wire) > workspace_files.WIRE_LIMIT:
            raise ValueError("File request exceeds transfer limit")
        api = container.client.api
        command = ["python", "-I", "-c", inspect.getsource(workspace_files), self.workspace_root]
        exec_id = api.exec_create(container.id, command, stdin=True, workdir=self.workspace_root)["Id"]
        channel = api.exec_start(exec_id, socket=True)
        try:
            sock = getattr(channel, "_sock", channel)
            sock.settimeout(60)
            sock.sendall(wire)
            response = bytearray()
            for stream, chunk in frames_iter(channel, tty=False):
                if stream != 1 or len(response) + len(chunk) > workspace_files.WIRE_LIMIT:
                    raise OSError("Invalid workspace response")
                response.extend(chunk)
        finally:
            channel.close()
        if api.exec_inspect(exec_id)["ExitCode"] != 0:
            raise OSError("Workspace operation failed")
        result = json.loads(response)
        if not isinstance(result, dict):
            raise OSError("Invalid workspace response")
        if result.get("error") == "file_not_found":
            raise FileNotFoundError(path)
        if result.get("error"):
            raise ValueError("Workspace entry unavailable")
        return result

    def read_file(self, path: str) -> str:
        return self.read_file_bytes(path).decode()

    def read_file_bytes(self, path: str) -> bytes:
        return base64.b64decode(self._file_operation("download", path)["data"], validate=True)

    def write_file(self, path: str, content: str) -> None:
        self.write_file_bytes(path, content.encode())

    def write_file_bytes(self, path: str, content: bytes) -> None:
        if len(content) > workspace_files.FILE_LIMIT:
            raise ValueError("File exceeds transfer limit")
        self._file_operation("upload", path, data=base64.b64encode(content).decode())

    def list_files(self, path: str = ".") -> list[dict]:
        return cast(list[dict[str, Any]], self._file_operation("ls", path)["entries"])

    def path_exists(self, path: str) -> bool:
        try:
            return bool(self._file_operation("exists", path)["exists"])
        except FileNotFoundError:
            return False

    def glob_files(self, pattern: str, path: str = ".") -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self._file_operation("glob", path, pattern=pattern)["matches"])

    def grep_files(self, pattern: str, path: str = ".", glob: str | None = None) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self._file_operation("grep", path, pattern=pattern, glob=glob)["matches"])

    def terminate(self) -> None:
        """Stop and remove the per-session container deterministically."""
        with self._container_lock:
            self._retired = True
            if self._container is None:
                return
            # Keep the handle and prevent replacement until the daemon confirms removal.
            from docker.errors import NotFound  # type: ignore[import-not-found]

            try:
                self._container.remove(force=True)
            except NotFound:
                pass
            self._container = None
