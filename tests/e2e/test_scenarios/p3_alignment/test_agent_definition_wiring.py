"""Agent selection, system prompts, and validation of removed inline fields."""

from __future__ import annotations

import json
import os
import uuid

import pytest

from tests.e2e.test_scenarios.conftest import (
    ScenarioTestClient,
    is_terminal_stream_event,
    stream_completed,
)


def _unique(prefix: str = "agent") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _collect_events(
    api_client: ScenarioTestClient,
    session_id: str,
    content: str,
    timeout: float = 30.0,
) -> list[dict]:
    """Parse SSE stream into a list of event dicts."""
    events: list[dict] = []
    current_event_type: str | None = None

    try:
        async with api_client.client.stream(
            "POST",
            f"{api_client.base_url}/sessions/{session_id}/messages",
            json={"content": content},
            headers={
                "Accept": "text/event-stream",
                "Content-Type": "application/json",
                **api_client.scope_header,
            },
            timeout=timeout,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line.startswith("event: "):
                    current_event_type = line[7:].strip()
                elif line.startswith("data: "):
                    try:
                        payload = json.loads(line[6:])
                        if current_event_type:
                            payload["event"] = current_event_type
                        events.append(payload)
                        if is_terminal_stream_event(payload):
                            break
                        current_event_type = None
                    except json.JSONDecodeError:
                        continue
    except Exception:
        pass

    return events


def _assembled_response(events: list[dict]) -> str:
    """Concatenate token event content into a full response string."""
    return "".join(e.get("content", "") for e in events if e.get("event") == "token")


def _strict_llm_semantics_enabled() -> bool:
    return os.getenv("COGNITION_STRICT_LLM_E2E", "").lower() in {"1", "true", "yes"}


@pytest.mark.asyncio
@pytest.mark.e2e
class TestAgentSystemPrompt:
    """Per-agent system_prompt is consumed and affects agent behavior."""

    async def test_custom_system_prompt_takes_effect(self, api_client: ScenarioTestClient) -> None:
        """An agent registered with a distinctive system_prompt produces a response
        that reflects that prompt.

        We register an agent instructed to always prefix its reply with a unique
        marker string. This is unambiguous: if the marker appears in the response,
        the system prompt was consumed.
        """
        agent_name = _unique("agent")
        marker = f"MARKER-{uuid.uuid4().hex[:6].upper()}"

        # Register agent with a distinctive system prompt
        create_resp = await api_client.post(
            "/agents",
            json={
                "name": agent_name,
                "system_prompt": (
                    f"You are a test agent. "
                    f"Always start every reply with the exact string: {marker}"
                ),
            },
        )
        assert create_resp.status_code == 201, create_resp.text

        try:
            session_id = await api_client.create_session(_unique("session"), agent_name=agent_name)
            try:
                events = await _collect_events(api_client, session_id, "Hello")
                response_text = _assembled_response(events)

                assert stream_completed(events), "Stream did not complete"
                if not response_text and not _strict_llm_semantics_enabled():
                    pytest.skip("Configured E2E model did not emit assistant token content")

                assert marker in response_text, (
                    f"Expected marker '{marker}' in response but got: {response_text[:200]}"
                )
            finally:
                await api_client.delete(f"/sessions/{session_id}")
        finally:
            await api_client.delete(f"/agents/{agent_name}")

    async def test_two_agents_different_prompts_different_responses(
        self, api_client: ScenarioTestClient
    ) -> None:
        """Two agents with different system prompts produce different responses
        to the same message.

        This validates that agent-level system_prompt isolation works — agent A's
        prompt doesn't bleed into agent B's session.
        """
        marker_a = f"ALPHA-{uuid.uuid4().hex[:6].upper()}"
        marker_b = f"BETA-{uuid.uuid4().hex[:6].upper()}"
        agent_a = _unique("agent-a")
        agent_b = _unique("agent-b")

        for name, marker in [(agent_a, marker_a), (agent_b, marker_b)]:
            resp = await api_client.post(
                "/agents",
                json={
                    "name": name,
                    "system_prompt": (f"Always start every reply with: {marker}"),
                },
            )
            assert resp.status_code == 201, resp.text

        try:
            session_a = await api_client.create_session(_unique(), agent_name=agent_a)
            session_b = await api_client.create_session(_unique(), agent_name=agent_b)

            try:
                events_a = await _collect_events(api_client, session_a, "Hello")
                events_b = await _collect_events(api_client, session_b, "Hello")

                response_a = _assembled_response(events_a)
                response_b = _assembled_response(events_b)
                if not (response_a and response_b) and not _strict_llm_semantics_enabled():
                    pytest.skip("Configured E2E model did not emit assistant token content")

                assert marker_a in response_a, (
                    f"Agent A marker '{marker_a}' not in: {response_a[:200]}"
                )
                assert marker_b in response_b, (
                    f"Agent B marker '{marker_b}' not in: {response_b[:200]}"
                )
                # Sanity: each agent's marker should NOT be in the other's response
                assert marker_b not in response_a, "Agent B's marker leaked into Agent A's response"
                assert marker_a not in response_b, "Agent A's marker leaked into Agent B's response"
            finally:
                await api_client.delete(f"/sessions/{session_a}")
                await api_client.delete(f"/sessions/{session_b}")
        finally:
            await api_client.delete(f"/agents/{agent_a}")
            await api_client.delete(f"/agents/{agent_b}")


@pytest.mark.asyncio
@pytest.mark.e2e
class TestAgentFallback:
    """Sessions bound to unknown agent names are rejected at creation time."""

    async def test_unknown_agent_name_rejected_at_session_creation(
        self, api_client: ScenarioTestClient
    ) -> None:
        """Creating a session with a non-existent agent_name returns 422.

        The API validates agent_name at session creation time and rejects
        unknown names immediately rather than silently falling back. This
        protects builders from accidentally running sessions with the wrong
        agent due to a typo.
        """
        response = await api_client.post(
            "/sessions",
            json={
                "title": _unique("session"),
                "agent_name": "definitely-does-not-exist-xyz-9999",
            },
        )
        assert response.status_code == 422, (
            f"Expected 422 for unknown agent_name, got {response.status_code}: {response.text}"
        )
        data = response.json()
        assert "detail" in data or "error" in data, (
            "422 response should include a detail or error message"
        )

    async def test_default_agent_session_works(self, api_client: ScenarioTestClient) -> None:
        """Sessions bound to the 'default' agent work normally."""
        session_id = await api_client.create_session(_unique("session"), agent_name="default")

        try:
            events = await _collect_events(api_client, session_id, "Say: pong")

            assert stream_completed(events), "Default agent session stream did not complete"
        finally:
            await api_client.delete(f"/sessions/{session_id}")


@pytest.mark.asyncio
@pytest.mark.e2e
class TestAgentSkills:
    @pytest.mark.parametrize("field", ["skills", "tools"])
    async def test_removed_inline_fields_rejected(self, api_client, field):
        name = _unique("legacy")
        value = [{"name": "review", "content": "# Review"}] if field == "skills" else ["ls"]
        response = await api_client.post(
            "/agents",
            json={"name": name, "system_prompt": "Review changes.", field: value},
        )
        assert response.status_code == 422
        assert field in str(response.json()["detail"])
        assert (await api_client.get(f"/agents/{name}")).status_code == 404
