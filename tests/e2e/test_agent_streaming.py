"""Native SSE frames, terminal state and message correlation."""

import json
import uuid

import httpx
import pytest


async def _turn(client, session, prompt):
    path = f"/sessions/{session}/messages"
    frames = []
    event_id = event = None
    retry = None
    async with client.stream(
        "POST", path, json={"content": prompt}, headers={"Accept": "text/event-stream"}
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        async for line in response.aiter_lines():
            if line.startswith("retry: "):
                retry = int(line[7:])
            elif line.startswith("id: "):
                event_id = line[4:]
            elif line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                assert event and event_id
                frames.append((event_id, event, json.loads(line[6:])))
                event_id = event = None

    assert retry is not None and retry > 0
    assert len({key for key, _, _ in frames}) == len(frames)
    kinds = [kind for _, kind, _ in frames]
    assert "error" not in kinds
    assert kinds[-1] == "done" and kinds.count("done") == 1
    terminal = frames[-1][2]
    if terminal.get("message_id"):
        uuid.UUID(terminal["message_id"])
    assert "usage" in kinds
    assert any(kind == "token" and data["content"] for _, kind, data in frames)
    [completed] = [
        data for _, kind, data in frames if kind == "run_state" and data["to_status"] == "idle"
    ]
    assert completed["session_id"] == session
    for _, kind, data in frames:
        if kind == "sandbox_lifecycle":
            assert data["phase"] and data["sandbox_backend"]
        if kind == "usage":
            assert data["status"]
    text = "".join(data["content"] for _, kind, data in frames if kind == "token")
    return completed["run_id"], text


@pytest.mark.e2e
async def test_consecutive_streams_produce_distinct_persisted_turns(
    server, scope_headers, e2e_agent_name
):
    async with httpx.AsyncClient(base_url=server, headers=scope_headers, timeout=30) as client:
        created = await client.post("/sessions", json={"agent_name": e2e_agent_name})
        assert created.status_code == 201
        sid = created.json()["id"]
        try:
            prompts = ["Hello", "What is 2 + 2? 🧮"]
            turns = [await _turn(client, sid, prompt) for prompt in prompts]
            runs = [run for run, _ in turns]
            assert len(set(runs)) == len(prompts)
            history = await client.get(f"/sessions/{sid}/messages")
            assert history.status_code == 200
            users = [m for m in history.json()["messages"] if m["role"] == "user"]
            assert [m["content"] for m in users] == prompts
            assert [m["metadata"]["run_id"] for m in users] == runs
            replies = [m for m in history.json()["messages"] if m["role"] == "assistant"]
            assert [m["content"] for m in replies] == [text for _, text in turns]
        finally:
            await client.delete(f"/sessions/{sid}")


@pytest.mark.e2e
async def test_stream_unknown_session_returns_404(server, scope_headers):
    async with httpx.AsyncClient(base_url=server, headers=scope_headers, timeout=30) as client:
        response = await client.post(
            "/sessions/missing-stream-session/messages",
            json={"content": "Hello"},
            headers={"Accept": "text/event-stream"},
        )
        assert response.status_code == 404
        assert "text/event-stream" not in response.headers.get("content-type", "")
