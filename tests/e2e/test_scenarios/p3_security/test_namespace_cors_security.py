"""CORS and response headers on a server using the default browser policy."""

import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.e2e]
ALLOWED = "http://localhost:3000"
DENIED = "https://unlisted.invalid"


async def test_credentialed_preflight_and_stream(api_client, session):
    url = f"/sessions/{session}/messages"
    preflight = await api_client.client.options(
        f"{api_client.base_url}{url}",
        headers={
            "Origin": ALLOWED,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert preflight.status_code == 200
    assert "POST" in preflight.headers["access-control-allow-methods"].split(", ")
    reply = await api_client.post(
        url,
        headers={"Origin": ALLOWED, "Accept": "text/event-stream"},
        json={"content": "Reply briefly."},
    )
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/event-stream")
    for response in (preflight, reply):
        assert response.headers["access-control-allow-origin"] == ALLOWED
        assert response.headers["access-control-allow-credentials"] == "true"
        assert "origin" in response.headers["vary"].lower()


async def test_unlisted_origin_cannot_read_responses(api_client):
    preflight = await api_client.client.options(
        f"{api_client.base_url}/sessions",
        headers={"Origin": DENIED, "Access-Control-Request-Method": "POST"},
    )
    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in preflight.headers
    response = await api_client.get("/sessions", headers={"Origin": DENIED})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


async def test_browser_response_headers(api_client):
    response = await api_client.get("/sessions", headers={"Origin": ALLOWED})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
