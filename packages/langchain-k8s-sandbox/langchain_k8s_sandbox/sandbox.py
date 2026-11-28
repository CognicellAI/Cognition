"""Kubernetes sandbox backend using kubernetes-sigs/agent-sandbox.

This module provides ``K8sSandbox``, a :class:`deepagents.backends.sandbox.BaseSandbox`
subclass that runs commands in Kubernetes Sandbox CRs managed by the agent-sandbox
controller. It uses the ``k8s-agent-sandbox`` Python SDK for sandbox lifecycle and
command execution.

Design decisions:
- Lazy initialization: Sandbox CR is created on first ``execute()``, not in ``__init__``.
  This avoids paying for sandboxes in sessions that never execute code.
- Labels: Generic dict passed through to the Sandbox CR. Callers (Cognition) populate
  these with user/org/project/session IDs for multi-tenant scoping.
- TTL: Applied via the Sandbox CR's ``spec.shutdownTime`` field after creation,
  since the SDK's ``create_sandbox()`` does not expose a TTL parameter.
- File operations: Inherited from ``BaseSandbox`` — all file ops pipe shell commands
  through ``execute()``. Native SDK file transfer is a future optimization.
- Sync only (v1): ``aexecute()`` is provided by ``SandboxBackendProtocol`` via
  ``asyncio.to_thread()`` wrapping this sync ``execute()``.
"""

from __future__ import annotations

import threading
from datetime import UTC
from typing import Any

import structlog
from deepagents.backends.protocol import (
    EditResult,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.sandbox import BaseSandbox

logger = structlog.get_logger(__name__)


class K8sSandbox(BaseSandbox):
    """deepagents sandbox backend using kubernetes-sigs/agent-sandbox.

    Each instance creates a Sandbox CR on first ``execute()`` and routes all
    commands through the agent-sandbox router to an isolated sandbox pod.

    Args:
        template: SandboxTemplate CR name that defines the sandbox pod spec.
        namespace: Kubernetes namespace for sandbox CRs.
        router_url: URL of the sandbox-router service (DirectConnection mode).
        labels: Labels applied to the Sandbox CR (e.g. scoping metadata).
        ttl: Time-to-live in seconds. Maps to ``shutdown_after_seconds``.
            Prevents resource leaks from abandoned sessions.
        server_port: Port the sandbox runtime listens on inside the pod.
        warm_pool: Optional SandboxWarmPool CR name for pre-warmed allocation.
    """

    def __init__(
        self,
        template: str = "cognition-sandbox",
        namespace: str = "default",
        router_url: str = "http://sandbox-router-svc.default.svc.cluster.local:8080",
        labels: dict[str, str] | None = None,
        ttl: int | None = None,
        server_port: int = 8888,
        warm_pool: str | None = None,
    ) -> None:
        self._template = template
        self._namespace = namespace
        self._router_url = router_url
        self._labels = labels or {}
        self._ttl = ttl
        self._server_port = server_port
        self._warm_pool = warm_pool

        self._sandbox_id = f"k8s-{id(self):x}"
        self._sandbox: Any | None = None
        self._client: Any | None = None
        self._lock = threading.Lock()
        self._teardown_status = "skipped"
        self._teardown_pod_name: str | None = None

    @property
    def id(self) -> str:
        """Return the unique identifier for this sandbox."""
        return self._sandbox_id

    def _ensure_sandbox(self) -> Any:
        """Lazily create the Sandbox CR on first use.

        Thread-safe: uses double-checked locking to prevent concurrent
        callers from creating duplicate Sandbox CRs.

        Returns:
            The agent-sandbox SDK Sandbox object.

        Raises:
            RuntimeError: If the k8s-agent-sandbox SDK is not installed
                or sandbox creation fails.
        """
        if self._teardown_status == "pending":
            raise RuntimeError("Sandbox teardown is pending")
        if self._sandbox is not None:
            return self._sandbox

        with self._lock:
            if self._teardown_status == "pending":
                raise RuntimeError("Sandbox teardown is pending")
            if self._sandbox is not None:
                return self._sandbox

            try:
                from k8s_agent_sandbox import SandboxClient
                from k8s_agent_sandbox.models import SandboxDirectConnectionConfig
            except ImportError as e:
                raise RuntimeError(
                    "k8s-agent-sandbox is required for K8sSandbox. "
                    "Install with: pip install langchain-k8s-sandbox[k8s]"
                ) from e

            connection_config = SandboxDirectConnectionConfig(
                api_url=self._router_url,
                server_port=self._server_port,
            )
            self._client = SandboxClient(connection_config=connection_config)

            create_kwargs: dict[str, Any] = {
                "template": self._template,
                "namespace": self._namespace,
                "labels": self._labels,
            }

            logger.info(
                "Creating K8s sandbox",
                template=self._template,
                namespace=self._namespace,
                labels=self._labels,
                ttl=self._ttl,
            )

            self._sandbox = self._client.create_sandbox(**create_kwargs)
            self._teardown_status = "not_started"

            sandbox_name = getattr(self._sandbox, "sandbox_id", None) or getattr(
                self._sandbox, "claim_name", None
            )
            if sandbox_name:
                self._sandbox_id = str(sandbox_name)

            if self._ttl is not None:
                self._apply_shutdown_time(self._sandbox_id)

            logger.info("K8s sandbox created", sandbox_id=self._sandbox_id)
            return self._sandbox

    def _apply_shutdown_time(self, sandbox_name: str) -> None:
        """Set spec.shutdownTime on the Sandbox CR for automatic cleanup.

        The SDK's ``create_sandbox()`` does not expose a TTL parameter, so we
        patch the Sandbox CR directly using the Kubernetes API.

        Tries in-cluster config first (production), then falls back to
        ``~/.kube/config`` (local dev / CI).

        Args:
            sandbox_name: Name of the Sandbox CR to patch.
        """
        from datetime import datetime, timedelta

        try:
            from kubernetes import client as k8s_client
            from kubernetes.config import ConfigException

            try:
                from kubernetes.config import load_incluster_config

                load_incluster_config()
            except ConfigException:
                from kubernetes.config import load_kube_config

                load_kube_config()

            api = k8s_client.CustomObjectsApi()
            shutdown_time = (datetime.now(UTC) + timedelta(seconds=self._ttl or 0)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            body = {"spec": {"shutdownTime": shutdown_time}}
            api.patch_namespaced_custom_object(
                group="agents.x-k8s.io",
                version="v1alpha1",
                namespace=self._namespace,
                plural="sandboxes",
                name=sandbox_name,
                body=body,
            )
            logger.info(
                "Set sandbox shutdownTime",
                sandbox_id=sandbox_name,
                shutdown_time=shutdown_time,
            )
        except Exception as e:
            logger.warning("Failed to set sandbox shutdownTime", error=str(e))

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        """Execute a command inside the K8s sandbox pod.

        Commands are wrapped in ``sh -c`` so that shell features (heredocs,
        pipes, redirects, variable expansion) work correctly. The agent-sandbox
        SDK's ``commands.run()`` executes commands directly (like ``exec``),
        which does not interpret shell syntax.

        Args:
            command: Shell command to execute.
            timeout: Per-command timeout in seconds. Defaults to 300.

        Returns:
            ExecuteResponse with combined stdout+stderr, exit code, and
            truncation status.
        """
        sandbox = self._ensure_sandbox()
        deadline = 300 if timeout is None else timeout
        if deadline <= 0 or deadline > 3600:
            raise ValueError("Command deadline must be within 3600 seconds")
        try:
            result = sandbox.connector.send_request(
                "POST", "execute", json={"command": command, "timeout": deadline}, timeout=deadline + 5
            ).json()
        except Exception:
            # The response may have been lost while work was still running.
            self.terminate()
            raise RuntimeError("Sandbox command outcome unavailable") from None

        if result.get("timed_out"):
            self.terminate()
            if self._teardown_status != "complete":
                raise RuntimeError("Command deadline exceeded; sandbox teardown pending")
        output = "\n".join(part for part in (result["stdout"], result["stderr"]) if part)
        return ExecuteResponse(output=output, exit_code=result["exit_code"], truncated=result.get("truncated", False))

    def _files(self, op: str, path: str | None, **params: Any) -> dict:
        sandbox = self._ensure_sandbox()
        return sandbox.connector.send_request(
            "POST", "workspace/files", json={"op": op, "path": path, **params}, timeout=60
        ).json()

    def ls(self, path: str) -> LsResult:
        return LsResult(**self._files("ls", path))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**self._files("read", file_path, offset=offset, limit=limit))

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**self._files("write", file_path, content=content))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(**self._files("edit", file_path, old=old_string, new=new_string, replace_all=replace_all))

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**self._files("glob", path, pattern=pattern))

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None, *, max_count: int | None = None) -> GrepResult:
        return GrepResult(**self._files("grep", path, pattern=pattern, glob=glob, max_count=max_count))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        sandbox = self._ensure_sandbox()
        results = []
        for path, data in files:
            try:
                if len(data) > 8 * 1024 * 1024:
                    raise ValueError("File exceeds upload limit")
                sandbox.connector.send_request("POST", "upload", files={"file": (path, data)}, timeout=60)
                results.append(FileUploadResponse(path=path))
            except Exception:
                results.append(FileUploadResponse(path=path, error="invalid_path"))
        return results

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        sandbox = self._ensure_sandbox()
        results = []
        for path in paths:
            try:
                content = sandbox.files.read(path)
                results.append(FileDownloadResponse(path=path, content=content))
            except Exception:
                results.append(FileDownloadResponse(path=path, error="file_not_found"))
        return results

    @property
    def runtime_metadata(self) -> dict[str, str]:
        """Expose observed teardown state to lifecycle owners."""
        return {"teardown_status": self._teardown_status}

    def terminate(self) -> None:
        """Request deletion and check once; callers retry while status is pending.

        Keep the handle until the claim, Sandbox and its known Pod are absent.
        API errors propagate without converting uncertain deletion into success.
        """
        with self._lock:
            if self._sandbox is None:
                return
            self._teardown_status = "pending"
            sandbox = self._sandbox
            if self._teardown_pod_name is None:
                # Resolve before deletion; never infer an unknown Pod is absent.
                record = self._read_resource("sandboxes", sandbox.sandbox_id)
                if record is None:
                    return
                name = record.get("metadata", {}).get("annotations", {}).get(
                    "agents.x-k8s.io/pod-name"
                )
                if not isinstance(name, str) or not name:
                    return
                self._teardown_pod_name = name
            sandbox.terminate()
            if self._read_resource("sandboxclaims", sandbox.claim_name) is not None:
                return
            if self._read_resource("sandboxes", sandbox.sandbox_id) is not None:
                return
            if self._read_resource("pods", self._teardown_pod_name) is not None:
                return
            self._sandbox = None
            self._client = None
            self._teardown_pod_name = None
            self._teardown_status = "complete"
            logger.info("K8s sandbox deletion observed", sandbox_id=self._sandbox_id)

    def _read_resource(self, kind: str, name: str) -> Any | None:
        """Read exact provider resources with bounded requests; only 404 is absence."""
        from kubernetes.client.exceptions import ApiException

        sandbox = self._sandbox
        if sandbox is None:
            raise RuntimeError("Kubernetes sandbox is unavailable")
        helper = sandbox.k8s_helper
        try:
            if kind == "pods":
                return helper.core_v1_api.read_namespaced_pod(
                    name=name, namespace=self._namespace, _request_timeout=(5, 10)
                )
            group = (
                "extensions.agents.x-k8s.io"
                if kind == "sandboxclaims" else "agents.x-k8s.io"
            )
            return helper.custom_objects_api.get_namespaced_custom_object(
                group=group, version="v1alpha1", namespace=self._namespace,
                plural=kind, name=name, _request_timeout=(5, 10),
            )
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise
