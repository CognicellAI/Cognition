"""Health, readiness, MVP session operations and cross-user visibility."""

from __future__ import annotations

import httpx
import pytest

from tests.e2e.conftest import E2E_DEFAULT_AGENT_NAME, ensure_e2e_agent, ensure_e2e_provider

# Generous timeout for SSE streams through mock LLM
SSE_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


async def _ensure_builder_agent(
    client: httpx.AsyncClient, server: str, headers: dict[str, str]
) -> None:
    """Provision the default E2E Agent in an exact builder-authorized scope."""
    await ensure_e2e_provider(client, server, headers=headers)
    await ensure_e2e_agent(client, server, E2E_DEFAULT_AGENT_NAME, headers=headers)


@pytest.mark.asyncio
class TestP0EndToEnd:
    """E2E tests for P0 features."""

    async def test_scoping_isolation(self, server: str) -> None:
        """Test that scoped sessions are isolated."""
        async with httpx.AsyncClient(timeout=SSE_TIMEOUT) as client:
            alice_headers = {"X-Cognition-Scope-User": "alice"}
            bob_headers = {"X-Cognition-Scope-User": "bob"}
            await _ensure_builder_agent(client, server, alice_headers)
            await _ensure_builder_agent(client, server, bob_headers)

            alice_resp = await client.post(
                f"{server}/sessions",
                json={"title": "alice-session", "agent_name": "default"},
                headers=alice_headers,
            )

            assert alice_resp.status_code == 201
            alice_session_id = alice_resp.json()["id"]

            bob_resp = await client.post(
                f"{server}/sessions",
                json={"title": "bob-session", "agent_name": "default"},
                headers=bob_headers,
            )
            assert bob_resp.status_code == 201
            bob_session_id = bob_resp.json()["id"]

            alice_list = await client.get(
                f"{server}/sessions",
                headers=alice_headers,
            )
            alice_sessions = alice_list.json()["sessions"]
            assert any(s["id"] == alice_session_id for s in alice_sessions)
            assert not any(s["id"] == bob_session_id for s in alice_sessions)

    async def test_health_and_ready(self, server: str) -> None:
        """Test health and readiness endpoints."""
        async with httpx.AsyncClient(timeout=SSE_TIMEOUT) as client:
            health = await client.get(f"{server}/health")
            assert health.status_code == 200
            assert health.json()["status"] == "healthy"

            ready = await client.get(f"{server}/ready")
            assert ready.status_code == 200
            assert ready.json()["ready"] is True

    async def test_session_crud(self, server: str, scope_headers: dict[str, str]) -> None:
        """Test basic session create/read/list/delete lifecycle."""
        async with httpx.AsyncClient(timeout=SSE_TIMEOUT) as client:
            create_resp = await client.post(
                f"{server}/sessions",
                json={"title": "crud-test", "agent_name": "default"},
                headers=scope_headers,
            )
            assert create_resp.status_code == 201
            session_id = create_resp.json()["id"]

            get_resp = await client.get(f"{server}/sessions/{session_id}", headers=scope_headers)
            assert get_resp.status_code == 200
            assert get_resp.json()["title"] == "crud-test"

            list_resp = await client.get(f"{server}/sessions", headers=scope_headers)
            assert list_resp.status_code == 200
            sessions = list_resp.json()["sessions"]
            assert any(s["id"] == session_id for s in sessions)

            del_resp = await client.delete(f"{server}/sessions/{session_id}", headers=scope_headers)
            assert del_resp.status_code == 204

            get_resp2 = await client.get(f"{server}/sessions/{session_id}", headers=scope_headers)
            assert get_resp2.status_code == 404
