"""Runtime abort behavior and model and Agent discovery."""

import pytest

from tests.e2e.test_scenarios.conftest import ScenarioTestClient


@pytest.mark.e2e
async def test_idle_abort_is_idempotent_and_allows_a_new_turn(api_client, session):
    path = f"/sessions/{session}"
    for _ in range(2):
        abort = await api_client.post(f"{path}/abort")
        assert abort.status_code == 200
        assert abort.json()["success"] is True
        assert abort.json()["message"]
    assert (await api_client.get(path)).json()["status"] == "idle"
    reply = await api_client.send_message(session, "Hello after abort")
    assert reply.status_code == 200
    assert "event: done" in reply.text
    assert "event: error" not in reply.text
    runs = await api_client.get(f"{path}/runs")
    assert runs.status_code == 200
    assert [run["status"] for run in runs.json()["runs"]] == ["done"]


@pytest.mark.e2e
class TestAgentIntrospection:
    """Agent revision and model discovery."""

    async def test_get_models_returns_model_list(self, api_client: ScenarioTestClient) -> None:
        """ISSUE-008: GET /models returns available models."""
        resp = await api_client.get("/models")
        assert resp.status_code == 200

        data = resp.json()
        assert "models" in data
        assert isinstance(data["models"], list)

        if data["models"]:
            model = data["models"][0]
            # Verify required fields
            assert "id" in model
            assert "provider" in model
            # Optional fields may be present
            if "display_name" in model:
                assert isinstance(model["display_name"], str)
            if "capabilities" in model:
                assert isinstance(model["capabilities"], list)

    async def test_agent_listing_matches_active_revision(self, api_client):
        name = api_client.default_agent_name
        listing = await api_client.get("/agents")
        assert listing.status_code == 200
        [summary] = [item for item in listing.json()["agents"] if item["name"] == name]
        response = await api_client.get(f"/agents/{name}")
        assert response.status_code == 200
        detail = response.json()
        for key in ("name", "revision", "definition_digest", "mcp", "a2a"):
            assert summary[key] == detail[key]
        assert detail["system_prompt"]
        for item in (summary, detail):
            assert "tools" not in item and "skills" not in item
