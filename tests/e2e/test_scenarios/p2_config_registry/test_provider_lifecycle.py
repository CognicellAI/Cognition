"""Exercise the provider registry without selecting a live upstream."""

import asyncio
import uuid

import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.e2e]
PROVIDERS = "/models/providers"


def _provider(priority=10):
    return {
        "id": f"test_mock-{uuid.uuid4().hex}",
        "provider": "mock",
        "model": "mock-model",
        "priority": priority,
        "enabled": False,
    }


async def _listed(api_client, ids):
    response = await api_client.get(PROVIDERS)
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == len(body["providers"])
    return [item for item in body["providers"] if item["id"] in ids]


async def test_provider_lifecycle(api_client):
    payload = _provider()
    key = payload["id"]
    path = f"{PROVIDERS}/{key}"
    created = await api_client.post(PROVIDERS, json=payload)
    assert created.status_code == 201, created.text
    try:
        assert payload.items() <= created.json().items()
        [stored] = await _listed(api_client, {key})
        assert payload.items() <= stored.items()

        updated = {**payload, "model": "mock-replacement"}
        upsert = await api_client.post(PROVIDERS, json=updated)
        assert upsert.status_code == 201
        [stored] = await _listed(api_client, {key})
        assert updated.items() <= stored.items()

        for priority in range(5):
            changed = await api_client.patch(path, json={"priority": priority})
            assert changed.status_code == 200
            assert changed.json()["priority"] == priority
        [stored] = await _listed(api_client, {key})
        assert {**updated, "priority": 4}.items() <= stored.items()
    finally:
        deleted = await api_client.delete(path)
        assert deleted.status_code == 204
    assert await _listed(api_client, {key}) == []
    assert (await api_client.patch(path, json={"priority": 1})).status_code == 404
    assert (await api_client.delete(path)).status_code == 404


async def test_concurrent_registration_preserves_priority_order(api_client):
    providers = [_provider(priority) for priority in reversed(range(10))]
    ids = {item["id"] for item in providers}
    try:
        results = await asyncio.gather(
            *(api_client.post(PROVIDERS, json=item) for item in providers)
        )
        assert [result.status_code for result in results] == [201] * len(providers)
        listed = await _listed(api_client, ids)
        assert [item["id"] for item in listed] == [item["id"] for item in reversed(providers)]
    finally:
        await asyncio.gather(*(api_client.delete(f"{PROVIDERS}/{key}") for key in ids))


async def test_invalid_provider_id_rejected(api_client):
    payload = {**_provider(), "id": "invalid id!"}
    result = await api_client.post(PROVIDERS, json=payload)
    assert result.status_code == 422


async def test_unbound_provider_cannot_select_credentials(api_client):
    payload = {
        **_provider(),
        "provider": "openai",
        "model": f"unbound-{uuid.uuid4().hex}",
        "api_key_env": "UNBOUND_TEST_CREDENTIAL",
    }
    result = await api_client.post(PROVIDERS, json=payload)
    assert result.status_code == 403, result.text
    assert await _listed(api_client, {payload["id"]}) == []
