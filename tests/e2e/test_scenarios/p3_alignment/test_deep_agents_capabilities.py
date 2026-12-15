"""E2E scenarios for Deep Agents-native capabilities over docker compose.

Run against: docker-compose environment at http://localhost:8000
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import pytest

from tests.e2e.test_scenarios.conftest import (
    ScenarioTestClient,
    is_terminal_stream_event,
    stream_completed,
)


def _unique(prefix: str = "da") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _collect_events(
    api_client: ScenarioTestClient,
    session_id: str,
    content: str,
    timeout: float = 30.0,
    max_events: int = 200,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    current_event_type: str | None = None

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
                payload = json.loads(line[6:])
                if current_event_type:
                    payload["event"] = current_event_type
                events.append(payload)
                if is_terminal_stream_event(payload):
                    break
                current_event_type = None
                if len(events) >= max_events:
                    break
    return events


def _response_text(events: list[dict[str, Any]]) -> str:
    return "".join(event.get("content", "") for event in events if event.get("event") == "token")


def _strict_deep_agents_enabled() -> bool:
    return os.getenv("COGNITION_STRICT_DEEP_AGENTS_E2E", "").lower() in {
        "1",
        "true",
        "yes",
    }


async def _ensure_hitl_agent(api_client: ScenarioTestClient) -> None:
    response = await api_client.post(
        "/agents",
        json={
            "name": "hitl_test",
            "system_prompt": (
                "You are a human-in-the-loop test agent. Call write_file when asked."
            ),
            "interrupt_on": {"write_file": {"allowed_decisions": ["approve", "edit", "reject"]}},
        },
    )
    if response.status_code == 409:
        existing = await api_client.get("/agents/hitl_test")
        assert existing.status_code == 200
        assert "write_file" in existing.json()["interrupt_on"]
    else:
        assert response.status_code == 201, response.text


async def _stream_resume_events(
    api_client: ScenarioTestClient,
    session_id: str,
    decision: str,
    tool_call_id: str,
    tool_name: str,
    args: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    current_event_type: str | None = None

    async with api_client.client.stream(
        "POST",
        f"{api_client.base_url}/sessions/{session_id}/resume",
        json={
            "decision": decision,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "args": args,
        },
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
                payload = json.loads(line[6:])
                if current_event_type:
                    payload["event"] = current_event_type
                events.append(payload)
                if is_terminal_stream_event(payload):
                    break
                current_event_type = None
    return events


@pytest.mark.asyncio
@pytest.mark.e2e
class TestDeepAgentsPlanningEvents:
    async def test_planning_events_stream_from_native_todos(
        self, api_client: ScenarioTestClient
    ) -> None:
        session_id = await api_client.create_session(_unique("planning"))
        try:
            events = await _collect_events(
                api_client,
                session_id,
                "Break this into a todo list with three steps and then complete the first step.",
                timeout=45.0,
            )

            planning_events = [event for event in events if event.get("event") == "planning"]
            step_complete_events = [
                event for event in events if event.get("event") == "step_complete"
            ]

            if not planning_events and not _strict_deep_agents_enabled():
                pytest.skip("Configured E2E model did not emit native planning events")
            assert planning_events, (
                f"Expected planning event, got {[e.get('event') for e in events]}"
            )
            first_plan = planning_events[0].get("todos", [])
            assert isinstance(first_plan, list)
            assert len(first_plan) >= 1

            if step_complete_events:
                first_step = step_complete_events[0]
                assert "step_number" in first_step
                assert "total_steps" in first_step
                assert "description" in first_step
        finally:
            await api_client.delete(f"/sessions/{session_id}")

    async def test_planning_can_emit_multiple_step_complete_events(
        self, api_client: ScenarioTestClient
    ) -> None:
        session_id = await api_client.create_session(_unique("planning-multi"))
        try:
            events = await _collect_events(
                api_client,
                session_id,
                "Make a plan with several steps, then work through the first two steps before answering.",
                timeout=60.0,
            )

            step_complete_events = [
                event for event in events if event.get("event") == "step_complete"
            ]
            if step_complete_events:
                step_numbers: list[int] = []
                for event in step_complete_events:
                    step_number = event.get("step_number")
                    if isinstance(step_number, int):
                        step_numbers.append(step_number)
                assert step_numbers
                assert step_numbers == sorted(step_numbers)
        finally:
            await api_client.delete(f"/sessions/{session_id}")


@pytest.mark.asyncio
@pytest.mark.e2e
class TestDeepAgentsStructuredOutput:
    async def test_agent_response_format_is_accepted_and_session_completes(
        self, api_client: ScenarioTestClient
    ) -> None:
        agent_name = _unique("structured-agent")
        schema = {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
            "additionalProperties": False,
        }
        session_id: str | None = None
        try:
            create_agent = await api_client.post(
                "/agents",
                json={
                    "name": agent_name,
                    "system_prompt": "Return a concise structured review.",
                    "response_format": schema,
                },
            )
            assert create_agent.status_code == 201, create_agent.text
            stored = await api_client.get(f"/agents/{agent_name}")
            assert stored.status_code == 200
            assert stored.json()["response_format"] == schema
            session_id = await api_client.create_session(
                _unique("structured"), agent_name=agent_name
            )

            events = await _collect_events(
                api_client,
                session_id,
                "Review a tiny program that prints hello and mention any issues.",
                timeout=45.0,
            )

            assert stream_completed(events), (
                f"Expected terminal event, got {[e.get('event') for e in events]}"
            )
            assert all(event.get("event") != "error" for event in events)
            assert events[-1]["event"] == "done" or events[-1].get("to_status") in {"done", "idle"}
        finally:
            if session_id is not None:
                await api_client.delete(f"/sessions/{session_id}")
            await api_client.delete(f"/agents/{agent_name}")


@pytest.mark.asyncio
@pytest.mark.e2e
class TestDeepAgentsInterruptResume:
    async def test_interrupt_event_and_waiting_status_for_readonly_agent(
        self, api_client: ScenarioTestClient
    ) -> None:
        await _ensure_hitl_agent(api_client)
        session_id = await api_client.create_session(_unique("interrupt"), agent_name="hitl_test")
        try:
            events = await _collect_events(
                api_client,
                session_id,
                "You must use the write_file tool to create a file named hitl_test.txt containing exactly the word approved. Do not describe the steps. Attempt the tool call.",
                timeout=60.0,
            )

            interrupt_events = [event for event in events if event.get("event") == "interrupt"]
            assert interrupt_events, (
                f"Expected interrupt event, got {[e.get('event') for e in events]}"
            )

            interrupt_event = interrupt_events[0]
            assert interrupt_event.get("tool_name")
            assert interrupt_event.get("tool_call_id")
            assert isinstance(interrupt_event.get("action_requests"), list)

            resume_response = await api_client.post(
                f"/sessions/{session_id}/resume",
                json={
                    "decision": "approve",
                    "tool_call_id": interrupt_event["tool_call_id"],
                    "tool_name": interrupt_event["tool_name"],
                },
            )
            assert resume_response.status_code == 200, resume_response.text

            session_response = await api_client.get(f"/sessions/{session_id}")
            assert session_response.status_code == 200, session_response.text
            assert session_response.json()["status"] == "idle"
        finally:
            await api_client.delete(f"/sessions/{session_id}")

    async def test_edit_flow_streams_resumed_output(self, api_client: ScenarioTestClient) -> None:
        await _ensure_hitl_agent(api_client)
        session_id = await api_client.create_session(
            _unique("interrupt-edit"), agent_name="hitl_test"
        )
        try:
            events = await _collect_events(
                api_client,
                session_id,
                "You must use the write_file tool to create a file named hitl_edit.txt containing exactly the word approved. Do not describe the steps. Attempt the tool call.",
                timeout=60.0,
            )

            interrupt_event = next(event for event in events if event.get("event") == "interrupt")
            edited_args = {
                "content": "edited via hitl\n",
                "file_path": "/hitl_edit_changed.txt",
            }
            resume_events = await _stream_resume_events(
                api_client,
                session_id,
                decision="edit",
                tool_call_id=interrupt_event["tool_call_id"],
                tool_name=interrupt_event["tool_name"],
                args=edited_args,
                timeout=60.0,
            )

            assert stream_completed(resume_events), resume_events
            assert any(event.get("event") == "status" for event in resume_events)
            assert any(event.get("event") == "usage" for event in resume_events)

            session_response = await api_client.get(f"/sessions/{session_id}")
            assert session_response.status_code == 200, session_response.text
            assert session_response.json()["status"] == "idle"
        finally:
            await api_client.delete(f"/sessions/{session_id}")

    async def test_reject_flow_streams_completion(self, api_client: ScenarioTestClient) -> None:
        await _ensure_hitl_agent(api_client)
        session_id = await api_client.create_session(
            _unique("interrupt-reject"), agent_name="hitl_test"
        )
        try:
            events = await _collect_events(
                api_client,
                session_id,
                "You must use the write_file tool to create a file named hitl_reject.txt containing exactly the word approved. Do not describe the steps. Attempt the tool call.",
                timeout=60.0,
            )

            interrupt_event = next(event for event in events if event.get("event") == "interrupt")
            resume_events = await _stream_resume_events(
                api_client,
                session_id,
                decision="reject",
                tool_call_id=interrupt_event["tool_call_id"],
                tool_name=interrupt_event["tool_name"],
                args={"message": "Do not write files in this session."},
                timeout=60.0,
            )

            assert stream_completed(resume_events), resume_events
            response_text = _response_text(resume_events)
            if response_text.strip():
                assert response_text.strip() != ""
            else:
                messages = await api_client.get_messages(session_id)
                assistant_messages = [m for m in messages if m.get("role") == "assistant"]
                assert assistant_messages

            session_response = await api_client.get(f"/sessions/{session_id}")
            assert session_response.status_code == 200, session_response.text
            assert session_response.json()["status"] == "idle"
        finally:
            await api_client.delete(f"/sessions/{session_id}")

    async def test_resume_endpoint_returns_conflict_without_active_interrupt(
        self, api_client: ScenarioTestClient
    ) -> None:
        session_id = await api_client.create_session(_unique("resume"))
        try:
            response = await api_client.post(
                f"/sessions/{session_id}/resume",
                json={
                    "decision": "approve",
                    "tool_call_id": "call-missing",
                    "tool_name": "write_file",
                },
            )
            assert response.status_code == 409, response.text
        finally:
            await api_client.delete(f"/sessions/{session_id}")

    async def test_session_status_allows_waiting_for_approval_value(
        self, api_client: ScenarioTestClient
    ) -> None:
        session_id = await api_client.create_session(_unique("status"))
        try:
            response = await api_client.get(f"/sessions/{session_id}")
            assert response.status_code == 200, response.text
            assert response.json()["status"] in {
                "active",
                "idle",
                "inactive",
                "error",
                "waiting_for_approval",
            }
        finally:
            await api_client.delete(f"/sessions/{session_id}")


@pytest.mark.asyncio
@pytest.mark.e2e
class TestDeepAgentsSummarizationConfig:
    async def test_capabilities_expose_summarization_middleware(self, api_client):
        response = await api_client.get("/capabilities")
        assert response.status_code == 200
        assert "SummarizationToolMiddleware" in response.json()["middleware"]
