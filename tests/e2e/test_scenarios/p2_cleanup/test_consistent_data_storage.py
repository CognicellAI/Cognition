"""Check durable history independently of model wording or token counts."""

from datetime import datetime

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


@pytest.mark.parametrize(
    "content",
    ["Hello", "Quotes: ' \"\nTab:\t <tag> & \\", "こんにちは 🧠 café", "content " * 500 + "end"],
    ids=["simple", "escaped", "unicode", "long"],
)
async def test_user_input_round_trips_exactly(api_client, session, content):
    sent = await api_client.send_message(session, content)
    assert sent.status_code == 200
    history = await api_client.get_messages(session)
    [user] = [item for item in history if item["role"] == "user"]
    assert user["content"] == content
    assert user["session_id"] == session
    assert any(item["role"] == "assistant" and item["content"] for item in history)


async def test_paginated_history_after_follow_up(api_client, session):
    path = f"/sessions/{session}"
    prompts = ["The project uses FastAPI.", "It stores data in SQLite.", "Summarize the stack."]
    for prompt in prompts:
        sent = await api_client.send_message(session, prompt)
        assert sent.status_code == 200
        detail = await api_client.get(path)
        assert detail.status_code == 200
        assert detail.json()["id"] == session

    history = await api_client.get_messages(session)
    assert await api_client.get_messages(session) == history
    users = [msg for msg in history if msg["role"] == "user"]
    assert [msg["content"] for msg in users] == prompts
    assert len({msg["id"] for msg in history}) == len(history)
    assert all(msg["session_id"] == session for msg in history)
    timestamps = [datetime.fromisoformat(msg["created_at"]) for msg in history]
    assert all(value.tzinfo is not None for value in timestamps)
    assert timestamps == sorted(timestamps)

    runs = await api_client.get(f"{path}/runs")
    assert runs.status_code == 200
    assert runs.json()["total"] == len(prompts)
    assert {msg["metadata"]["run_id"] for msg in users} == {
        run["id"] for run in runs.json()["runs"] if run["status"] == "done"
    }

    for offset in range(0, len(history) + 2, 2):
        response = await api_client.get(f"{path}/messages", params={"offset": offset, "limit": 2})
        assert response.status_code == 200
        page = response.json()
        assert page["messages"] == history[offset : offset + 2]
        assert page["total"] == len(history)
        assert page["has_more"] is (offset + 2 < len(history))
