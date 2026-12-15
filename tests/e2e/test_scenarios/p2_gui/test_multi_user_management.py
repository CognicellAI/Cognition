"""Metadata is a listing filter within a scope. It does not authorize access."""

import uuid

import pytest


@pytest.mark.e2e
async def test_session_filter_and_rename_preserve_separate_histories(api_client):
    team = uuid.uuid4().hex
    sessions = {}
    for member in ("alice", "bob"):
        sid = await api_client.create_session(member, metadata={"team": team, "member": member})
        sessions[member] = sid
        reply = await api_client.send_message(sid, f"Notes for {member}")
        assert reply.status_code == 200

    listing = await api_client.get("/sessions", params={"metadata.team": team})
    assert listing.status_code == 200
    assert {item["id"] for item in listing.json()["sessions"]} == set(sessions.values())

    renamed = await api_client.patch(f"/sessions/{sessions['alice']}", json={"title": "Review"})
    assert renamed.status_code == 200
    for member, sid in sessions.items():
        result = await api_client.get(
            "/sessions", params={"metadata.team": team, "metadata.member": member}
        )
        assert result.status_code == 200
        [item] = result.json()["sessions"]
        assert item["id"] == sid
        assert item["title"] == ("Review" if member == "alice" else "bob")
        history = await api_client.get_messages(sid)
        assert [msg["content"] for msg in history if msg["role"] == "user"] == [
            f"Notes for {member}"
        ]
