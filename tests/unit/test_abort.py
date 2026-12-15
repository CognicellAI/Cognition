"""HTTP abort behavior with the provisioned test Agent."""

from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from server.app.api.dependencies import get_session_agent_manager_dep
from server.app.main import app

client = TestClient(app)


class TestAbortFunctionality:
    """Test the abort endpoint functionality."""

    def test_abort_nonexistent_session(self):
        """Test aborting a non-existent session returns 404."""
        response = client.post("/sessions/non-existent-id/abort")

        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_abort_signals_the_requested_thread(self, monkeypatch):
        created = client.post("/sessions", json={"agent_name": "default"})
        assert created.status_code == 201
        session = created.json()
        runtime = AsyncMock()
        manager = get_session_agent_manager_dep()
        monkeypatch.setattr(
            manager,
            "get_runtime",
            lambda session_id: runtime if session_id == session["id"] else None,
        )

        response = client.post(f"/sessions/{session['id']}/abort")

        assert response.status_code == 200
        runtime.abort.assert_awaited_once_with(session["thread_id"])

    def test_idle_abort_is_idempotent_and_keeps_session_usable(self):
        created = client.post("/sessions", json={"agent_name": "default"})
        assert created.status_code == 201
        url = f"/sessions/{created.json()['id']}"

        for _ in range(2):
            response = client.post(f"{url}/abort")
            assert response.status_code == 200
            assert response.json() == {"success": True, "message": "Operation aborted"}

        assert client.get(url).json()["status"] == "idle"
        reply = client.post(
            f"{url}/messages",
            json={"content": "Message after abort"},
            headers={"Accept": "text/event-stream"},
        )
        assert reply.status_code == 200
        runs = client.get(f"{url}/runs").json()
        assert runs["total"] == 1
        assert runs["runs"][0]["session_id"] == created.json()["id"]
        events = client.get(f"{url}/events").json()["events"]
        assert "message.user.accepted" in {event["event_type"] for event in events}
