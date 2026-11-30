"""Exercise the README's first turn with the OpenAI SDK and an offline transport."""

import json
import re
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient


def test_first_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from server.app import settings

    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text()
    quickstart = readme.split("## Quick start", 1)[1].split("## Documentation", 1)[0]
    yaml = quickstart.split("<<'YAML'\n", 1)[1].split("\nYAML", 1)[0]
    grant = quickstart.split("COGNITION_PROVIDER_BINDINGS='", 1)[1].split("'", 1)[0]
    agent, session, message = [json.loads(body) for body in re.findall(r"-d '([^']+)'", quickstart)]

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".cognition").mkdir()
    (tmp_path / ".cognition/config.yaml").write_text(yaml)
    monkeypatch.setenv("COGNITION_LOCAL_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("COGNITION_PERSISTENCE_BACKEND", "sqlite")
    monkeypatch.setenv("COGNITION_PERSISTENCE_URI", str(tmp_path / "state.db"))
    monkeypatch.setenv("COGNITION_ALLOW_UNSAFE_LOCAL_EXECUTION", "true")
    monkeypatch.setenv("OPENAI_API_BASE", quickstart.split("OPENAI_API_BASE=", 1)[1].split()[0])
    monkeypatch.setenv("COGNITION_PROVIDER_BINDINGS", grant)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test-key")
    monkeypatch.setattr(settings, "_settings", None)
    requests = []

    async def respond(transport: object, request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        payload = json.loads(request.content)
        assert str(request.url) == "https://api.openai.com/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer offline-test-key"
        assert payload["model"] == "gpt-4o-mini"
        assert any(m["content"] == message["content"] for m in payload["messages"])
        frames = []
        for content, finish in [("Hello from the quick start.", None), ("", "stop")]:
            chunk = {
                "id": "chatcmpl-offline",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": payload["model"],
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": content},
                        "finish_reason": finish,
                    }
                ],
            }
            frames.append("data: " + json.dumps(chunk))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="\n\n".join([*frames, "data: [DONE]", ""]) + "\n",
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    from server.app.main import app

    with TestClient(app) as client:
        assert client.get("/ready").status_code == 200
        assert client.post("/agents", json=agent).status_code == 201
        created = client.post("/sessions", json=session)
        assert created.status_code == 201, created.text
        reply = client.post(
            f"/sessions/{created.json()['id']}/messages",
            json=message,
            headers={"Accept": "text/event-stream"},
        )
        assert reply.status_code == 200, reply.text
        assert requests and "Hello from the quick start." in reply.text, reply.text
        assert "event: done" in reply.text, reply.text
