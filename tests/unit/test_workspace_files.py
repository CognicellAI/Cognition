"""Exercise workspace file policy with real files under disposable roots."""

import pytest

from server.app.execution.workspace_files import operate


@pytest.mark.parametrize(
    "path",
    [
        ".cognition/config.yaml",
        ".cognition/agents/reviewer.md",
        "project/.cognition/agent.py",
        "../sibling/file",
        "invalid\x00name",
    ],
    ids=["config", "agents", "nested", "parent", "invalid"],
)
def test_rejected_write_does_not_create_files(tmp_path, path):
    root = tmp_path / "workspace"
    root.mkdir()
    with pytest.raises(ValueError):
        operate(str(root), {"op": "write", "path": path, "content": "ignored"})
    assert list(root.iterdir()) == []
    assert not (tmp_path / "sibling").exists()


def test_sibling_workspace_and_link_are_outside_the_assigned_root(tmp_path):
    root = tmp_path / "workspace"
    sibling = tmp_path / "workspace-other"
    root.mkdir()
    sibling.mkdir()
    (root / "link").symlink_to(sibling, target_is_directory=True)
    with pytest.raises(ValueError):
        operate(str(root), {"op": "write", "path": str(sibling / "file"), "content": "other"})
    with pytest.raises(OSError):
        operate(str(root), {"op": "write", "path": "link/file", "content": "other"})
    assert list(sibling.iterdir()) == []


def test_workspace_search_omits_private_configuration(tmp_path):
    private = tmp_path / ".cognition"
    private.mkdir()
    (private / "config.yaml").write_text("unique marker")
    root = str(tmp_path)
    path = "docs/notes.txt"
    operate(root, {"op": "write", "path": path, "content": "unique marker"})
    assert operate(root, {"op": "read", "path": path})["file_data"]["content"] == "unique marker"
    assert {row["path"] for row in operate(root, {"op": "ls"})["entries"]} == {"/docs/"}
    matches = operate(root, {"op": "grep", "pattern": "unique marker"})["matches"]
    assert [row["path"] for row in matches] == [f"/{path}"]
