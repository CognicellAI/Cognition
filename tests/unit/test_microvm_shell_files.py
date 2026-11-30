"""The guest transport binds standard Deep Agents operations to a single lease."""

from unittest.mock import MagicMock

from deepagents.backends.protocol import ExecuteResponse, FileUploadResponse
from deepagents.backends.sandbox import BaseSandbox

from server.app.agent.microvm_shell_files import MicroVmShellFiles


def test_virtual_and_physical_paths_share_one_guest_destination():
    tools = MicroVmShellFiles(MagicMock(), "/work")
    assert tools.workspace_path("src/run") == tools.workspace_path("/src/run") == "/work/src/run"
    assert tools.workspace_path("/work/src/run") == "/work/src/run"
    assert tools.workspace_path("/") == "/work"
    assert type(tools).write is BaseSandbox.write
    assert type(tools).read is BaseSandbox.read
    assert type(tools).edit is BaseSandbox.edit


def test_large_command_uses_transfer_and_propagates_guest_result():
    guest = MagicMock()
    guest.upload_files.side_effect = lambda files: [FileUploadResponse(path=files[0][0])]
    guest.execute.return_value = ExecuteResponse(output="guest", exit_code=7)
    tools = MicroVmShellFiles(guest, "/workspace")
    command = "a" * 50000
    assert tools.execute(command, timeout=42) is guest.execute.return_value
    (staged, payload), = guest.upload_files.call_args.args[0]
    assert payload == command.encode()
    assert staged.startswith("/workspace/.upload-")
    assert staged in guest.execute.call_args.args[0]
    assert guest.execute.call_args.kwargs == {"timeout": 42}


def test_failed_transfer_does_not_invoke_guest_command():
    guest = MagicMock()
    guest.upload_files.return_value = [FileUploadResponse(path="temporary", error="permission_denied")]
    tools = MicroVmShellFiles(guest, "/workspace")
    response, = tools.upload_files([("/workspace/keep.py", b"replacement")])
    assert response.path == "/workspace/keep.py"
    assert response.error == "permission_denied"
    guest.execute.assert_not_called()


def test_linux_guest_file_tools_share_a_filesystem(tmp_path):
    """Run the upstream tool commands on an ordinary filesystem without a provider."""
    import shlex
    import subprocess
    import sys
    from pathlib import Path

    import pytest

    if sys.platform != "linux":
        pytest.skip("The MicroVM guest supplies Linux coreutils")
    guest = MagicMock()

    def transfer(files):
        for path, data in files:
            assert Path(path).parent == tmp_path
            Path(path).write_bytes(data)
        return [FileUploadResponse(path=path) for path, _ in files]

    def execute(command, *, timeout=None):
        result = subprocess.run(
            ["sh", "-c", command], cwd=tmp_path, capture_output=True, text=True,
            timeout=timeout or 20, check=False,
        )
        return ExecuteResponse(output=result.stdout + result.stderr, exit_code=result.returncode)

    guest.execute.side_effect = execute
    guest.upload_files.side_effect = transfer
    files = MicroVmShellFiles(guest, str(tmp_path))
    path = files.workspace_path("/bin/report.sh")
    assert files.write(path, "initial").error is None
    assert files.write(path, "#!/bin/sh\necho before\n").error is None
    assert "before" in files.read(path).file_data["content"]
    Path(path).chmod(0o750)
    assert files.edit(path, "before", "after").error is None
    result = files.execute(shlex.quote(path))
    assert result.exit_code == 0 and result.output.strip() == "after"
    assert Path(path).stat().st_mode & 0o777 == 0o750
    assert list(tmp_path.glob(".upload-*")) == []
