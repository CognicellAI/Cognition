"""Discovery of tool middleware and removal of the Python tool registry."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
class TestToolSecurityTrustModel:
    """Test P3-SEC-1: Tool security trust model documentation and validation."""

    async def test_tool_security_middleware_still_active(self, api_client) -> None:
        response = await api_client.get("/capabilities")
        assert response.status_code == 200
        middleware = response.json().get("middleware", [])
        assert "ToolSecurityMiddleware" in middleware

    async def test_python_tool_registry_api_removed(self, api_client) -> None:
        """Cognition no longer exposes API/file Python tool registration."""
        response = await api_client.get("/tools")
        assert response.status_code == 404
