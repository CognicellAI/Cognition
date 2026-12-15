"""Builder-provisioned subagents are visible but cannot own primary sessions."""

import uuid

import pytest


@pytest.mark.e2e
async def test_subagent_discovery_and_session_admission(api_client):
    name = f"researcher-{uuid.uuid4().hex}"
    definition = {
        "name": name,
        "description": "Research specialist",
        "system_prompt": "You are a careful research subagent.",
        "mode": "subagent",
    }
    created = await api_client.post("/agents", json=definition)
    assert created.status_code == 201
    try:
        listing = await api_client.get("/agents")
        assert listing.status_code == 200
        names = {item["name"] for item in listing.json()["agents"]}
        assert {"default", "readonly", name} <= names

        detail = await api_client.get(f"/agents/{name}")
        assert detail.status_code == 200
        agent = detail.json()
        assert definition.items() <= agent.items()
        assert agent["hidden"] is False
        assert agent["native"] is False

        session = await api_client.post("/sessions", json={"agent_name": name})
        assert session.status_code == 422
    finally:
        await api_client.delete(f"/agents/{name}")
