"""Scoped Agent and provider reads must honor the caller identity."""

from __future__ import annotations

import uuid

import pytest


def _unique(prefix: str = "scoped") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture(autouse=True)
async def require_scoping(api_client):
    if not api_client.scope_header:
        pytest.skip("Scoping not enabled on this server")


@pytest.mark.asyncio
@pytest.mark.e2e
class TestScopeIsolation:
    """Verify that scope headers isolate config entities per user."""

    async def test_unscoped_agent_create_rejected_when_scoping_enabled(self, api_client) -> None:
        """An Agent cannot be created without scope headers when scoping is enabled."""
        name = _unique("global")

        # Create WITHOUT scope header — use raw client to bypass the
        # api_client's default scope_header set by setup_scoping().
        create_resp = await api_client.client.post(
            f"{api_client.base_url}/agents",
            json={"name": name, "system_prompt": "Scoped."},
            headers={"Content-Type": "application/json"},
        )
        assert create_resp.status_code == 403

    async def test_user_scoped_agent_invisible_to_other_user(self, api_client) -> None:
        """An Agent created under Alice's scope is not visible to Bob."""
        name = _unique("alice-private")

        # Create as Alice
        alice_create = await api_client.client.post(
            f"{api_client.base_url}/agents",
            json={"name": name, "system_prompt": "Alice only."},
            headers={
                "X-Cognition-Scope-User": "alice-scope-test",
                "Content-Type": "application/json",
            },
        )
        assert alice_create.status_code == 201

        # Bob should NOT see it
        bob_get = await api_client.client.get(
            f"{api_client.base_url}/agents/{name}",
            headers={"X-Cognition-Scope-User": "bob-scope-test"},
        )
        assert bob_get.status_code == 404

        # Alice can see her own
        alice_get = await api_client.client.get(
            f"{api_client.base_url}/agents/{name}",
            headers={"X-Cognition-Scope-User": "alice-scope-test"},
        )
        assert alice_get.status_code == 200

        # Cleanup — delete as Alice
        await api_client.client.delete(
            f"{api_client.base_url}/agents/{name}",
            headers={"X-Cognition-Scope-User": "alice-scope-test"},
        )

    async def test_user_scoped_provider_invisible_to_other_user(self, api_client) -> None:
        """A provider created under Alice's scope is not visible when listed as Bob."""
        provider_id = _unique("alice-prov")

        # Create as Alice
        alice_create = await api_client.client.post(
            f"{api_client.base_url}/models/providers",
            json={"id": provider_id, "provider": "mock", "model": "mock-model"},
            headers={
                "X-Cognition-Scope-User": "alice-scope-test",
                "Content-Type": "application/json",
            },
        )
        assert alice_create.status_code == 201

        # Bob's provider list should NOT include it
        bob_list = await api_client.client.get(
            f"{api_client.base_url}/models/providers",
            headers={"X-Cognition-Scope-User": "bob-scope-test"},
        )
        assert bob_list.status_code == 200
        bob_ids = [p["id"] for p in bob_list.json()["providers"]]
        assert provider_id not in bob_ids

        # Alice's provider list SHOULD include it
        alice_list = await api_client.client.get(
            f"{api_client.base_url}/models/providers",
            headers={"X-Cognition-Scope-User": "alice-scope-test"},
        )
        assert alice_list.status_code == 200
        alice_ids = [p["id"] for p in alice_list.json()["providers"]]
        assert provider_id in alice_ids

        # Cleanup
        await api_client.client.delete(
            f"{api_client.base_url}/models/providers/{provider_id}",
            headers={"X-Cognition-Scope-User": "alice-scope-test"},
        )

    async def test_unscoped_agent_listing_is_rejected(self, api_client) -> None:
        listing = await api_client.client.get(f"{api_client.base_url}/agents")
        assert listing.status_code == 403
