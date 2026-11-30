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
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime_server.app), base_url="http://sandbox.test"
    ) as client:
        yield client


async def test_file_service_confines_nested_files_and_bounds_publication(
    client, tmp_path, monkeypatch
):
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


async def test_command_deadline_reaps_child_and_health_remains_available(
    client, tmp_path, monkeypatch
):
    child = asyncio.create_task(
        client.post("/execute", json={"command": "sleep 0.7 && touch late-marker", "timeout": 0.2})
    )
    await asyncio.sleep(0.05)
    assert not child.done()
    assert (await client.get("/")).json()["status"] == "ok"
    assert (await child).json()["exit_code"] == 124
    await asyncio.sleep(0.65)
    assert not (tmp_path / "late-marker").exists()
    monkeypatch.setattr(runtime_server, "OUTPUT_LIMIT", 8)
    result = await client.post(
        "/execute",
        json={"command": f"{shlex.quote(sys.executable)} -c 'print(123456789012)'", "timeout": 3},
    )
    assert result.json()["stdout"] == "12345678"
    assert result.json()["truncated"]


async def test_microvm_image_protocol_with_real_process_and_workspace(tmp_path):
    import threading
    from http.server import ThreadingHTTPServer

    from tests.unit.test_publication_files import runtime_module

    module = runtime_module()
    module.WORKSPACE_ROOT = tmp_path
    module.MAX_CAPTURE_BYTES = 8
    service = ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{service.server_port}", trust_env=False
        ) as http:
            assert (
                await http.post("/upload", json={"path": "nested/name", "content": "hello"})
            ).is_success
            assert (
                await http.post("/workspace/files", json={"op": "read", "path": "nested/name"})
            ).json()["file_data"]["content"] == "hello"
            (tmp_path / "alias").symlink_to(tmp_path / "nested", target_is_directory=True)
            assert (await http.post("/download", json={"path": "alias/name"})).status_code == 400
            assert (
                await http.post("/upload", json={"path": "alias/name", "content": "other"})
            ).status_code == 400
            assert (tmp_path / "nested/name").read_text() == "hello"
            task = asyncio.create_task(
                http.post(
                    "/execute",
                    json={
                        "command": ["sh", "-c", "sleep 0.7 && touch late"],
                        "timeout_seconds": 0.15,
                    },
                )
            )
            await asyncio.sleep(0.04)
            assert not task.done() and (await http.get("/healthz")).is_success
            assert (await task).json()["timed_out"]
            await asyncio.sleep(0.7)
            assert not (tmp_path / "late").exists()
            output = (await http.post("/execute", json={"command": ["printf", "123456789"]})).json()
            assert output["truncated"] and output["stdout"] == "12345678"
    finally:
        await asyncio.to_thread(service.shutdown)
        service.server_close()
        thread.join()
