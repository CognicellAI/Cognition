"""Test scenarios for agent switching functionality."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
class TestAgentSwitching:
    """Test switching agents within a session."""

    async def test_switch_agent_in_session(self, api_client):
        """Test that updating session agent_name changes the active agent."""
        # Use fixture-provisioned builder Agents: "default" and "readonly".

        # 1. Create session with the fixture default Agent.
        response = await api_client.post("/sessions", json={"title": "Switch Test"})
        assert response.status_code == 201
        session_data = response.json()
        session_id = session_data["id"]
        assert session_data["agent_name"] == "default"

        # 2. Verify initial state
        response = await api_client.get(f"/sessions/{session_id}")
        assert response.json()["agent_name"] == "default"

        # 3. Switch agent to "readonly"
        response = await api_client.patch(
            f"/sessions/{session_id}", json={"agent_name": "readonly"}
        )
        assert response.status_code == 200
        assert response.json()["agent_name"] == "readonly"

        # 4. Verify persistence
        response = await api_client.get(f"/sessions/{session_id}")
        assert response.json()["agent_name"] == "readonly"

        # 5. Try switching back to "default"
        response = await api_client.patch(f"/sessions/{session_id}", json={"agent_name": "default"})
        assert response.status_code == 200
        assert response.json()["agent_name"] == "default"

    async def test_switch_to_invalid_agent(self, api_client):
        """Test that switching to an invalid agent fails."""
        # Create session with default agent
        response = await api_client.post("/sessions", json={"title": "Test Session"})
        assert response.status_code == 201
        session_id = response.json()["id"]

        # Try to switch to non-existent agent
        response = await api_client.patch(
            f"/sessions/{session_id}", json={"agent_name": "nonexistent"}
        )
        assert response.status_code == 422
        assert "Invalid or unknown agent" in response.json()["detail"]
        unchanged = await api_client.get(f"/sessions/{session_id}")
        assert unchanged.status_code == 200
        assert unchanged.json()["agent_name"] == "default"
