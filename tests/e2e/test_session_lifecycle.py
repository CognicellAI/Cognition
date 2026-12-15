"""Session creation, pause, cancellation, and abort via the native API."""

from __future__ import annotations

import uuid

import httpx
import pytest

SSE_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class TestSessionStateMachine:
    """Check the persisted state after each operation."""

    async def test_idempotent_creation(self, server: str, scope_headers: dict[str, str]) -> None:
        """Same idempotency_key returns the existing session, not a new one."""
        key = f"idem-{uuid.uuid4().hex[:12]}"

        async with httpx.AsyncClient(timeout=SSE_TIMEOUT) as client:
            resp1 = await client.post(
                f"{server}/sessions",
                json={"title": "idempotent-test", "agent_name": "default", "idempotency_key": key},
                headers=scope_headers,
            )
            assert resp1.status_code == 201
            session_id = resp1.json()["id"]
            assert resp1.json()["idempotency_key"] == key

            resp2 = await client.post(
                f"{server}/sessions",
                json={
                    "title": "idempotent-test",
                    "agent_name": "default",
                    "idempotency_key": key,
                },
                headers=scope_headers,
            )
            assert resp2.status_code == 201
            assert resp2.json()["id"] == session_id
            assert resp2.json()["idempotency_key"] == key

            conflict = await client.post(
                f"{server}/sessions",
                json={"title": "changed", "agent_name": "default", "idempotency_key": key},
                headers=scope_headers,
            )
            assert conflict.status_code == 409

    async def test_pause_idle_session_rejected(
        self, server: str, scope_headers: dict[str, str]
    ) -> None:
        """POST /sessions/{id}/pause rejects an idle session."""
        async with httpx.AsyncClient(timeout=SSE_TIMEOUT) as client:
            create_resp = await client.post(
                f"{server}/sessions",
                json={"title": "pause-test", "agent_name": "default"},
                headers=scope_headers,
            )
            assert create_resp.status_code == 201
            session_id = create_resp.json()["id"]
            assert create_resp.json()["status"] == "idle"

            pause_resp = await client.post(
                f"{server}/sessions/{session_id}/pause", headers=scope_headers
            )
            assert pause_resp.status_code == 409

            get_resp = await client.get(f"{server}/sessions/{session_id}", headers=scope_headers)
            assert get_resp.json()["status"] == "idle"

    async def test_pause_after_completed_run(
        self, server: str, scope_headers: dict[str, str]
    ) -> None:
        async with httpx.AsyncClient(
            base_url=server, headers=scope_headers, timeout=SSE_TIMEOUT
        ) as client:
            created = await client.post("/sessions", json={"agent_name": "default"})
            assert created.status_code == 201
            assert created.json()["status"] == "idle"
            path = f"/sessions/{created.json()['id']}"
            stream = await client.post(
                f"{path}/messages",
                json={"content": "Say hello."},
                headers={"Accept": "text/event-stream"},
            )
            assert stream.status_code == 200
            assert "event: done" in stream.text
            assert "event: error" not in stream.text
            assert (await client.get(path)).json()["status"] == "idle"
            assert (await client.post(f"{path}/pause")).status_code == 409

    async def test_cancel_session(self, server: str, scope_headers: dict[str, str]) -> None:
        """POST /sessions/{id}/cancel transitions to aborted (terminal)."""
        async with httpx.AsyncClient(timeout=SSE_TIMEOUT) as client:
            create_resp = await client.post(
                f"{server}/sessions",
                json={"title": "cancel-test", "agent_name": "default"},
                headers=scope_headers,
            )
            assert create_resp.status_code == 201
            session_id = create_resp.json()["id"]

            cancel_resp = await client.post(
                f"{server}/sessions/{session_id}/cancel", headers=scope_headers
            )
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["success"] is True
            assert cancel_resp.json()["status"] == "aborted"

            get_resp = await client.get(f"{server}/sessions/{session_id}", headers=scope_headers)
            assert get_resp.json()["status"] == "aborted"

    async def test_cancel_terminal_rejected(
        self, server: str, scope_headers: dict[str, str]
    ) -> None:
        """Canceling an already-aborted session returns 409."""
        async with httpx.AsyncClient(timeout=SSE_TIMEOUT) as client:
            create_resp = await client.post(
                f"{server}/sessions",
                json={"title": "cancel-terminal-test", "agent_name": "default"},
                headers=scope_headers,
            )
            session_id = create_resp.json()["id"]

            cancel1 = await client.post(
                f"{server}/sessions/{session_id}/cancel", headers=scope_headers
            )
            assert cancel1.status_code == 200

            cancel2 = await client.post(
                f"{server}/sessions/{session_id}/cancel", headers=scope_headers
            )
            assert cancel2.status_code == 409

    async def test_abort_cancels_stream(self, server: str, scope_headers: dict[str, str]) -> None:
        async with httpx.AsyncClient(
            base_url=server, headers=scope_headers, timeout=SSE_TIMEOUT
        ) as client:
            created = await client.post("/sessions", json={"agent_name": "default"})
            assert created.status_code == 201
            path = f"/sessions/{created.json()['id']}"
            async with client.stream(
                "POST",
                f"{path}/messages",
                json={"content": "Tell a story."},
                headers={"Accept": "text/event-stream"},
            ) as stream:
                assert stream.status_code == 200
                async for line in stream.aiter_lines():
                    if line.startswith("data: "):
                        break
                else:
                    pytest.fail("Stream closed without an event")
                abort = await client.post(f"{path}/abort")
                assert abort.status_code == 200
                assert abort.json()["success"] is True

            detail = await client.get(path)
            assert detail.status_code == 200
            runs = await client.get(f"{path}/runs")
            assert runs.status_code == 200
            [run] = runs.json()["runs"]
            # A fast model may have finished before the control request arrived.
            assert (run["status"], detail.json()["status"]) in {
                ("aborted", "aborted"),
                ("done", "idle"),
            }
