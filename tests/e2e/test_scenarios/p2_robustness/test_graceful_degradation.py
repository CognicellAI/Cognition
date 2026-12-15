"""Check progress across independent sessions and readiness after the burst."""

import asyncio

import pytest


@pytest.mark.e2e
async def test_concurrent_turns_finish_and_server_stays_ready(api_client):
    async def converse(index):
        sid = await api_client.create_session(f"Concurrent {index}")
        for turn in range(2):
            response = await api_client.send_message(sid, f"Reply briefly to {index}.{turn}")
            assert response.status_code == 200
        runs = await api_client.get(f"/sessions/{sid}/runs")
        assert runs.status_code == 200
        assert [run["status"] for run in runs.json()["runs"]] == ["done", "done"]
        return sid

    async with asyncio.timeout(45):
        sessions = await asyncio.gather(*(converse(index) for index in range(3)))
    assert len(set(sessions)) == 3

    health = await api_client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "healthy"
    assert isinstance(health.json()["circuit_breakers"], list)
    ready = await api_client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["ready"] is True
