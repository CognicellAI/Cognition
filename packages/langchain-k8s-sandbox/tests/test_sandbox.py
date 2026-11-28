"""Unit tests for K8sSandbox with mocked agent-sandbox SDK."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest

from langchain_k8s_sandbox.sandbox import K8sSandbox


class TestK8sSandboxInit:
    def test_init_stores_config(self) -> None:
        sandbox = K8sSandbox(
            template="test-template",
            namespace="test-ns",
            router_url="http://router:8080",
            labels={"cognition.io/user": "alice"},
            ttl=1800,
            warm_pool="test-pool",
        )
        assert sandbox._template == "test-template"
        assert sandbox._namespace == "test-ns"
        assert sandbox._router_url == "http://router:8080"
        assert sandbox._labels == {"cognition.io/user": "alice"}
        assert sandbox._ttl == 1800
        assert sandbox._warm_pool == "test-pool"

    def test_init_defaults(self) -> None:
        sandbox = K8sSandbox()
        assert sandbox._template == "cognition-sandbox"
        assert sandbox._namespace == "default"
        assert sandbox._ttl is None
        assert sandbox._warm_pool is None
        assert sandbox._labels == {}

    def test_id_property(self) -> None:
        sandbox = K8sSandbox()
        assert sandbox.id.startswith("k8s-")

    def test_lazy_init_no_sdk_calls(self) -> None:
        sandbox = K8sSandbox()
        assert sandbox._sandbox is None
        assert sandbox._client is None


class TestK8sSandboxEnsureSandbox:
    @patch("langchain_k8s_sandbox.sandbox.K8sSandbox._ensure_sandbox")
    def test_execute_calls_ensure_sandbox(self, mock_ensure: MagicMock) -> None:
        mock_sandbox = MagicMock()
        mock_sandbox.connector.send_request.return_value.json.return_value = {
            "stdout": "hello", "stderr": "", "exit_code": 0
        }
        mock_ensure.return_value = mock_sandbox

        sb = K8sSandbox()
        sb.execute("echo hello")
        mock_ensure.assert_called_once()

    def test_ensure_sandbox_raises_without_sdk(self) -> None:
        sb = K8sSandbox()
        with (
            patch.dict(
                "sys.modules", {"k8s_agent_sandbox": None, "k8s_agent_sandbox.models": None}
            ),
            pytest.raises(RuntimeError, match="k8s-agent-sandbox is required"),
        ):
            sb._ensure_sandbox()

    def test_ensure_sandbox_creates_sandbox_once(self) -> None:
        mock_sandbox_obj = MagicMock()
        mock_sandbox_obj.name = "test-sandbox-123"

        mock_client = MagicMock()
        mock_client.create_sandbox.return_value = mock_sandbox_obj

        with patch("langchain_k8s_sandbox.sandbox.K8sSandbox._ensure_sandbox"):
            pass

        with patch.dict(
            "sys.modules",
            {
                "k8s_agent_sandbox": MagicMock(SandboxClient=MagicMock(return_value=mock_client)),
                "k8s_agent_sandbox.models": MagicMock(
                    SandboxDirectConnectionConfig=MagicMock(return_value=MagicMock())
                ),
            },
        ):
            sb = K8sSandbox(template="test-tpl", namespace="test-ns", labels={"k": "v"}, ttl=600)

            with patch.object(sb, "_ensure_sandbox", return_value=mock_sandbox_obj):
                sb._ensure_sandbox()
                sb._ensure_sandbox()


class TestK8sSandboxExecute:
    def test_execute_success(self) -> None:
        sb = K8sSandbox()
        mock_sandbox = MagicMock()
        mock_sandbox.connector.send_request.return_value.json.return_value = {
            "stdout": "hello world", "stderr": "", "exit_code": 0
        }

        sb._sandbox = mock_sandbox

        result = sb.execute("echo hello")
        assert result.output == "hello world"
        assert result.exit_code == 0
        assert result.truncated is False

    def test_execute_with_stderr(self) -> None:
        sb = K8sSandbox()
        mock_sandbox = MagicMock()
        mock_sandbox.connector.send_request.return_value.json.return_value = {
            "stdout": "out", "stderr": "err", "exit_code": 1
        }

        sb._sandbox = mock_sandbox

        result = sb.execute("bad-command")
        assert "out" in result.output
        assert "err" in result.output
        assert result.exit_code == 1

    def test_lost_command_result_retires_sandbox(self) -> None:
        sb = K8sSandbox()
        sb._sandbox = MagicMock()
        sb._sandbox.connector.send_request.side_effect = ConnectionError("sandbox unreachable")
        with patch.object(sb, "terminate") as terminate, pytest.raises(RuntimeError, match="outcome unavailable"):
            sb.execute("echo hello")
        terminate.assert_called_once()

    def test_execute_timeout_forwarded(self) -> None:
        sb = K8sSandbox()
        mock_sandbox = MagicMock()
        mock_sandbox.connector.send_request.return_value.json.return_value = {
            "stdout": "ok", "stderr": "", "exit_code": 0
        }

        sb._sandbox = mock_sandbox

        sb.execute("long-command", timeout=120)
        mock_sandbox.connector.send_request.assert_called_once_with("POST", "execute", json={"command": "long-command", "timeout": 120}, timeout=125)


class TestK8sSandboxTerminate:
    @pytest.fixture(autouse=True)
    def absent_resources(self) -> Generator[None, None, None]:
        with patch.object(K8sSandbox, "_read_resource", return_value=None):
            yield

    def test_terminate_calls_sdk(self) -> None:
        sb = K8sSandbox()
        sb._teardown_pod_name = "pod-1"
        mock_sandbox = MagicMock()
        sb._sandbox = mock_sandbox

        sb.terminate()
        mock_sandbox.terminate.assert_called_once()
        assert sb._sandbox is None
        assert sb._client is None

    def test_terminate_idempotent(self) -> None:
        sb = K8sSandbox()
        sb._teardown_pod_name = "pod-1"
        sb.terminate()

    def test_terminate_failure_preserves_handle_for_retry(self) -> None:
        sb = K8sSandbox()
        sb._teardown_pod_name = "pod-1"
        mock_sandbox = MagicMock()
        mock_sandbox.terminate.side_effect = RuntimeError("cleanup failed")
        sb._sandbox = mock_sandbox

        client = MagicMock()
        sb._client = client
        with pytest.raises(RuntimeError, match="cleanup failed"):
            sb.terminate()
        assert sb._sandbox is mock_sandbox
        assert sb._client is client

        mock_sandbox.terminate.side_effect = None
        sb.terminate()
        assert mock_sandbox.terminate.call_count == 2
        assert sb._sandbox is None
        assert sb._client is None

    def test_execute_after_terminate_creates_new(self) -> None:
        sb = K8sSandbox()
        sb._teardown_pod_name = "pod-1"
        mock_sandbox = MagicMock()
        sb._sandbox = mock_sandbox

        sb.terminate()
        assert sb._sandbox is None


    def test_pending_pod_retains_handle_until_retry(self) -> None:
        sb = K8sSandbox()
        sb._teardown_pod_name = "pod-1"
        sandbox = MagicMock()
        sb._sandbox = sandbox
        with patch.object(sb, "_read_resource", side_effect=[None, None, {}]):
            sb.terminate()
        assert sb.runtime_metadata["teardown_status"] == "pending"
        assert sb._sandbox is sandbox
        sb.terminate()
        assert sb.runtime_metadata["teardown_status"] == "complete"
        assert sb._sandbox is None

    def test_unknown_pod_never_confirms_deletion(self) -> None:
        sb = K8sSandbox()
        sb._sandbox = MagicMock()
        sb.terminate()
        assert sb.runtime_metadata["teardown_status"] == "pending"
        sb._sandbox.terminate.assert_not_called()

    def test_observation_error_preserves_pending(self) -> None:
        sb = K8sSandbox()
        sb._sandbox = MagicMock()
        sb._teardown_pod_name = "pod-1"
        with (
            patch.object(sb, "_read_resource", side_effect=TimeoutError),
            pytest.raises(TimeoutError),
        ):
            sb.terminate()
        assert sb._sandbox is not None
        assert sb.runtime_metadata["teardown_status"] == "pending"

class TestK8sSandboxUploadDownload:
    def test_upload_preserves_nested_filename_and_bytes(self) -> None:
        sb = K8sSandbox()
        sb._sandbox = MagicMock()
        result = sb.upload_files([("notes/file.txt", b"hello")])[0]
        assert result.error is None
        sb._sandbox.connector.send_request.assert_called_once_with(
            "POST", "upload", files={"file": ("notes/file.txt", b"hello")}, timeout=60
        )

    def test_upload_reports_transport_failure(self) -> None:
        sb = K8sSandbox()
        sb._sandbox = MagicMock()
        sb._sandbox.connector.send_request.side_effect = OSError()
        assert sb.upload_files([("file", b"hello")])[0].error == "invalid_path"

    def test_download_preserves_bytes_and_reports_missing_files(self) -> None:
        sb = K8sSandbox()
        sb._sandbox = MagicMock()
        sb._sandbox.files.read.side_effect = [b"content", FileNotFoundError()]
        found, missing = sb.download_files(["file", "missing"])
        assert found.content == b"content"
        assert missing.error == "file_not_found"


class TestK8sResourceObservation:
    @pytest.mark.parametrize("kind", ["pods", "sandboxes", "sandboxclaims"])
    def test_only_not_found_means_absent(self, kind: str) -> None:
        exceptions = pytest.importorskip("kubernetes.client.exceptions")
        sb = K8sSandbox(namespace="isolated")
        sb._sandbox = MagicMock()
        helper = sb._sandbox.k8s_helper
        method = (
            helper.core_v1_api.read_namespaced_pod if kind == "pods"
            else helper.custom_objects_api.get_namespaced_custom_object
        )
        for status in (403, 429, 500):
            method.side_effect = exceptions.ApiException(status=status)
            with pytest.raises(exceptions.ApiException):
                sb._read_resource(kind, "owned-resource")
        method.side_effect = TimeoutError("unreachable")
        with pytest.raises(TimeoutError):
            sb._read_resource(kind, "owned-resource")
        method.side_effect = exceptions.ApiException(status=404)
        assert sb._read_resource(kind, "owned-resource") is None
        arguments = method.call_args.kwargs
        assert arguments["namespace"] == "isolated"
        assert arguments["name"] == "owned-resource"
        assert arguments["_request_timeout"] == (5, 10)
        if kind != "pods":
            assert arguments["plural"] == kind
            assert arguments["group"] == (
                "extensions.agents.x-k8s.io" if kind == "sandboxclaims"
                else "agents.x-k8s.io"
            )


def test_acquisition_rechecks_pending_after_lock() -> None:
    sb = K8sSandbox()
    lock = MagicMock()

    def teardown_started() -> None:
        sb._teardown_status = "pending"

    lock.__enter__.side_effect = teardown_started
    sb._lock = lock
    with pytest.raises(RuntimeError, match="teardown is pending"):
        sb._ensure_sandbox()
