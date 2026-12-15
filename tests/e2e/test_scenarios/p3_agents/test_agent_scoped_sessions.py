"""Agent selection, explicit session bindings and unrelated metadata updates."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
class TestAgentScopedSessions:
    """Test agent selection and session binding."""

    async def test_agents_list_structure(self, api_client) -> None:
        """Agent list has correct structure for UI rendering."""
        response = await api_client.get("/agents")

        assert response.status_code == 200
        data = response.json()

        # Structure validation
        assert "agents" in data
        assert isinstance(data["agents"], list)

        # Each agent should have UI-relevant fields
        for agent in data["agents"]:
            assert "name" in agent
            assert "description" in agent
            assert "mode" in agent

    async def test_agent_detail_structure_has_all_fields(self, api_client) -> None:
        """Agent detail has all fields needed for display."""
        response = await api_client.get("/agents/default")

        assert response.status_code == 200
        data = response.json()

        # All expected fields
        assert "name" in data
        assert "description" in data
        assert "mode" in data
        assert "hidden" in data
        assert "native" in data
        assert "model" in data
        assert "temperature" in data

    async def test_get_nonexistent_agent_returns_404(self, api_client) -> None:
        """Request for non-existent agent returns 404."""
        response = await api_client.get("/agents/nonexistent-agent-xyz123")

        assert response.status_code == 404

    async def test_distinct_bindings_in_session_list_and_detail(self, api_client):
        import uuid

        group = uuid.uuid4().hex
        expected = {}
        for agent in ("default", "readonly"):
            created = await api_client.post(
                "/sessions", json={"agent_name": agent, "metadata": {"group": group}}
            )
            assert created.status_code == 201
            assert created.json()["agent_name"] == agent
            expected[created.json()["id"]] = agent
        assert len(expected) == 2

        listing = await api_client.get("/sessions", params={"metadata.group": group})
        assert listing.status_code == 200
        assert {s["id"]: s["agent_name"] for s in listing.json()["sessions"]} == expected
        for sid, agent in expected.items():
            detail = await api_client.get(f"/sessions/{sid}")
            assert detail.status_code == 200
            assert detail.json()["agent_name"] == agent

    async def test_session_without_agent_name_is_rejected(self, api_client) -> None:
        """Session creation requires an explicit builder-provisioned agent_name."""
        response = await api_client.client.post(
            f"{api_client.base_url}/sessions",
            json={"title": "No Agent Specified Session"},
            headers=api_client.scope_header,
        )

        assert response.status_code == 422

    async def test_title_patch_preserves_agent_binding(self, api_client) -> None:
        # Create session with readonly agent
        create_resp = await api_client.post(
            "/sessions",
            json={"title": "Immutable Agent Session", "agent_name": "readonly"},
        )
        assert create_resp.status_code == 201
        session_id = create_resp.json()["id"]

        # Try to update title (not agent_name)
        patch_resp = await api_client.patch(
            f"/sessions/{session_id}",
            json={"title": "Updated Title"},
        )
        assert patch_resp.status_code == 200

        # Verify agent_name unchanged
        get_resp = await api_client.get(f"/sessions/{session_id}")
        assert get_resp.status_code == 200
        data = get_resp.json()

        assert data["agent_name"] == "readonly"
        assert data["title"] == "Updated Title"
