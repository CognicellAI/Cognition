"""Distinguish durable event replay from an interrupted message submission."""

import asyncio
import json

import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.e2e]


def _events(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = response.text.splitlines()
    rows = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
    ids = [int(line[4:]) for line in lines if line.startswith("id: ")]
    assert ids == [row["sequence"] for row in rows]
    assert ids == sorted(set(ids))
    return rows


async def test_replay_resumes_after_last_seen_event_without_resubmission(api_client, session):
    reply = await api_client.send_message(session, "Reply briefly.")
    assert reply.status_code == 200
    path = f"/sessions/{session}"
    run_id = (await api_client.get(path)).json()["latest_run_id"]
    url = f"{path}/runs/{run_id}/events/stream"
    events = _events(await api_client.get(url))
    assert all(row["run_id"] == run_id and row["visibility"] == "builder" for row in events)
    assert [row["event_type"] for row in events].count("message.user.accepted") == 1
    assert len(events) >= 3
    for index in (0, 1, -1):
        cursor = events[index]["sequence"]
        replay = await api_client.get(url, headers={"Last-Event-ID": str(cursor)})
        assert _events(replay) == [row for row in events if row["sequence"] > cursor]
    assert (await api_client.get(f"{path}/runs")).json()["total"] == 1


async def _disconnect_after_acceptance(api_client, session):
    async with api_client.client.stream(
        "POST",
        f"{api_client.base_url}/sessions/{session}/messages",
        json={"content": "Reply briefly."},
        headers={**api_client.scope_header, "Accept": "text/event-stream"},
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                break
        else:
            pytest.fail("No event received before disconnect")
    history = await api_client.get_messages(session)
    assert [msg["content"] for msg in history if msg["role"] == "user"] == ["Reply briefly."]


async def test_abort_after_disconnect_preserves_accepted_input(api_client, session):
    await _disconnect_after_acceptance(api_client, session)
    path = f"/sessions/{session}"
    abort = await api_client.post(f"{path}/abort")
    assert abort.status_code == 200
    assert abort.json()["success"] is True
    runs = await api_client.get(f"{path}/runs")
    assert runs.status_code == 200
    [run] = runs.json()["runs"]
    detail = await api_client.get(path)
    assert detail.status_code == 200
    # A fast provider can finish before the abort reaches the server.
    if run["status"] == "done":
        assert detail.json()["status"] == "idle"
    else:
        assert run["status"] == "aborted"
        assert detail.json()["status"] == "aborted"
        rejected = await api_client.post(f"{path}/messages", json={"content": "Next turn"})
        assert rejected.status_code == 409
    users = [msg for msg in await api_client.get_messages(session) if msg["role"] == "user"]
    assert [msg["metadata"]["run_id"] for msg in users] == [run["id"]]


class DisconnectedRunStillActiveError(AssertionError):
    """The original request closed while the session remained active."""


@pytest.mark.xfail(
    strict=True,
    raises=DisconnectedRunStillActiveError,
    reason="Early native SSE disconnect can leave a session active and block the next turn",
)
async def test_follow_up_after_interrupted_submission(api_client, session):
    path = f"/sessions/{session}"
    try:
        await _disconnect_after_acceptance(api_client, session)
        for _ in range(100):
            detail = await api_client.get(path)
            assert detail.status_code == 200
            if detail.json()["status"] != "active":
                break
            await asyncio.sleep(0.1)
        reply = await api_client.post(f"{path}/messages", json={"content": "Next turn"})
        if reply.status_code == 409 and detail.json()["status"] == "active":
            raise DisconnectedRunStillActiveError("Still active after ten seconds")
        assert reply.status_code == 200
        assert "event: done" in reply.text
    finally:
        await api_client.post(f"{path}/abort")
