"""Sandbox image contract using only disposable workspace files and child processes."""

import asyncio
import shlex
import sys

import httpx
import pytest

from deploy.sandbox import runtime_server


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_server, "WORKSPACE", str(tmp_path))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime_server.app),
                                 base_url="http://sandbox.test") as client:
        yield client


async def test_file_service_confines_nested_files_and_bounds_publication(client, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_server, "FILE_LIMIT", 8)
    async def upload(path, data):
        return await client.post("/upload", files={"file": (path, data)})
    assert (await upload("a/b.txt", b"hello")).status_code == 200
    assert (await client.get("/download/a/b.txt")).content == b"hello"
    assert (await upload("a/b.txt", b"x" * 9)).status_code == 413
    assert (await client.get("/download/a/b.txt")).content == b"hello"
    (tmp_path / "a/large").write_bytes(b"x" * 9)
    assert (await client.get("/download/a/large")).status_code == 413
    (tmp_path / "link").symlink_to(tmp_path / "a", target_is_directory=True)
    assert (await client.get("/download/link/b.txt")).status_code == 404
    assert (await upload("link/other", b"other")).status_code == 404
    assert not (tmp_path / "a/other").exists()
    assert {entry["name"] for entry in (await client.get("/list/")).json()} == {"a"}


async def test_command_deadline_reaps_child_and_health_remains_available(client, tmp_path, monkeypatch):
    child = asyncio.create_task(client.post("/execute", json={
        "command": "sleep 0.7 && touch late-marker", "timeout": 0.2}))
    await asyncio.sleep(0.05)
    assert not child.done()
    assert (await client.get("/")).json()["status"] == "ok"
    assert (await child).json()["exit_code"] == 124
    await asyncio.sleep(0.65)
    assert not (tmp_path / "late-marker").exists()
    monkeypatch.setattr(runtime_server, "OUTPUT_LIMIT", 8)
    result = await client.post("/execute", json={"command": f"{shlex.quote(sys.executable)} -c 'print(123456789012)'", "timeout": 3})
    assert result.json()["stdout"] == "12345678"
    assert result.json()["truncated"]
