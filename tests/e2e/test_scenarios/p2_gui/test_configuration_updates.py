"""Check the discovery documents consumed by clients."""

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


async def test_config_is_stable_and_describes_the_running_server(api_client):
    response = await api_client.get("/config")
    assert response.status_code == 200
    config = response.json()
    assert config == (await api_client.get("/config")).json()
    server = config["server"]
    assert server["scoping_enabled"] is bool(api_client.scope_header)
    assert server["host"] and 0 < server["port"] <= 65535
    assert server["log_level"]
    for key in ("burst", "per_minute"):
        assert isinstance(config["rate_limit"][key], int)
    providers = config["llm"]["available_providers"]
    assert providers
    for provider in providers:
        assert provider["id"] and provider["name"]
        assert isinstance(provider["models"], list)


async def test_capabilities_advertise_active_backend_and_protocol(api_client):
    response = await api_client.get("/capabilities")
    assert response.status_code == 200
    capabilities = response.json()
    assert capabilities["versions"]["cognition"]
    assert capabilities["versions"]["deepagents"]
    assert "sse" in capabilities["stream_protocols"]
    assert capabilities["deployment"]["sandbox_backend"] in capabilities["sandbox_backends"]
    assert isinstance(capabilities["features"]["mcp"], bool)
