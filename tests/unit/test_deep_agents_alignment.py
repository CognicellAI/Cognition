from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessageChunk

from server.app.agent.cognition_agent import CognitionContext, _resolve_response_format
from server.app.agent.resolver import RuntimeResolver
from server.app.agent.runtime import (
    ContextEvent,
    DeepAgentRuntime,
    HitlDecisionEvent,
    PlanningEvent,
    StepCompleteEvent,
    StructuredResponseEvent,
    _hitl_decision_event,
    _resolve_middleware,
)
from server.app.settings import Settings


class TestResponseFormatResolution:
    def test_resolves_inline_schema(self) -> None:
        schema = {"type": "object", "title": "Review"}
        assert _resolve_response_format(schema) == schema

    def test_rejects_unregistered_name(self) -> None:
        with pytest.raises(ValueError, match="Unknown registered output schema"):
            _resolve_response_format("fixture.UnregisteredSchema")


class TestMiddlewareResolution:
    def test_resolves_named_retry_middleware(self) -> None:
        from langchain.agents.middleware import ToolRetryMiddleware

        assert isinstance(_resolve_middleware("tool_retry"), ToolRetryMiddleware)

    def test_rejects_unknown_middleware(self) -> None:
        with pytest.raises(ValueError, match="Unknown declarative middleware"):
            _resolve_middleware({"name": "fixture.UnregisteredMiddleware"})


class TestTodoStreamingTranslation:
    @pytest.mark.asyncio
    async def test_updates_emit_planning_and_step_complete_events(self) -> None:
        agent = MagicMock()

        async def _astream(*args, **kwargs):
            yield {
                "type": "updates",
                "ns": (),
                "data": {
                    "write_todos": {
                        "todos": [
                            {"content": "research", "status": "pending"},
                            {"content": "implement", "status": "pending"},
                        ]
                    }
                },
            }
            yield {
                "type": "updates",
                "ns": (),
                "data": {
                    "write_todos": {
                        "todos": [
                            {"content": "research", "status": "completed"},
                            {"content": "implement", "status": "pending"},
                        ]
                    }
                },
            }

        agent.astream = _astream
        runtime = DeepAgentRuntime(agent=agent, checkpointer=MagicMock(), thread_id="thread-1")

        events = [event async for event in runtime.astream_events("hello", thread_id="thread-1")]

        assert any(isinstance(event, PlanningEvent) for event in events)
        assert any(isinstance(event, StepCompleteEvent) for event in events)

    @pytest.mark.asyncio
    async def test_updates_emit_structured_response_event(self) -> None:
        agent = MagicMock()

        async def _astream(*args, **kwargs):
            yield {
                "type": "updates",
                "ns": (),
                "data": {
                    "model": {
                        "structured_response": {
                            "text": "Here is a surface.",
                            "messages": [{"version": "v1.0"}],
                        }
                    }
                },
            }

        agent.astream = _astream
        runtime = DeepAgentRuntime(agent=agent, checkpointer=MagicMock(), thread_id="thread-1", structured_response_as_artifact=False)

        events = [event async for event in runtime.astream_events("hello", thread_id="thread-1")]

        structured = next(event for event in events if isinstance(event, StructuredResponseEvent))
        assert structured.value == {
            "text": "Here is a surface.",
            "messages": [{"version": "v1.0"}],
        }

    @pytest.mark.asyncio
    async def test_updates_emit_context_event_for_summarization_state(self) -> None:
        agent = MagicMock()

        async def _astream(*args, **kwargs):
            yield {
                "type": "updates",
                "ns": (),
                "data": {
                    "model": {
                        "_summarization_event": {
                            "cutoff_index": 8,
                            "file_path": "/conversation_history/summary-1",
                        }
                    }
                },
            }

        agent.astream = _astream
        runtime = DeepAgentRuntime(agent=agent, checkpointer=MagicMock(), thread_id="thread-1")

        events = [event async for event in runtime.astream_events("hello", thread_id="thread-1")]

        context_event = next(event for event in events if isinstance(event, ContextEvent))
        assert context_event.action == "summarized"
        assert context_event.run_id == "thread-1"
        assert context_event.summarized_messages == 8
        assert context_event.summary_id == "/conversation_history/summary-1"


class TestProviderModelPlumbing:
    def test_build_model_forwards_timeout_and_max_retries(self) -> None:
        settings = MagicMock(spec=Settings)
        settings.openai_api_key = None
        settings.openai_api_base = None
        settings.openai_compatible_api_key = MagicMock()
        settings.openai_compatible_api_key.get_secret_value.return_value = "test-key"
        settings.openai_compatible_base_url = "https://example.com/v1"
        settings.aws_region = "us-east-1"
        settings.aws_access_key_id = None
        settings.aws_access_key = None
        settings.aws_secret_access_key = None
        settings.aws_session_token = None
        settings.bedrock_role_arn = None
        resolver = RuntimeResolver(config_store=None, settings=settings)

        import httpx2
        with httpx2.Client() as http, patch("server.app.agent.resolver.init_chat_model") as init_model:
            init_model.return_value.root_client._client = http
            init_model.return_value.root_async_client._client = http
            resolver.build_model(
                provider="openai",
                model_id="gpt-4o",
                api_key="key",
                base_url=None,
                region=None,
                role_arn=None,
                temperature=0.1,
                max_retries=5,
                timeout=60,
            )

        _, kwargs = init_model.call_args
        assert kwargs["max_retries"] == 5
        assert kwargs["timeout"] == 60


class TestRuntimeResume:
    def test_hitl_decision_audit_increments_metric(self, monkeypatch) -> None:
        labels_seen: list[dict[str, str]] = []
        incremented = False

        class _Metric:
            def labels(self, **labels: str) -> _Metric:
                labels_seen.append(labels)
                return self

            def inc(self) -> None:
                nonlocal incremented
                incremented = True

        monkeypatch.setattr("server.app.agent.runtime.HITL_DECISION_COUNT", _Metric())

        event = _hitl_decision_event(
            context=CognitionContext.from_scope(
                {"tenant": "acme"},
                session_id="session-1",
                thread_id="thread-1",
            ),
            thread_id="thread-1",
            decision="edit",
            tool_name="write_file",
            args={"content": "secret", "path": "file.py"},
        )

        assert event.edited_arg_keys == ["content", "path"]
        assert "secret" not in str(event)
        assert "acme" not in str(event)
        assert labels_seen == [{"decision": "edit"}]
        assert incremented is True

    @pytest.mark.asyncio
    async def test_resume_uses_langgraph_command(self) -> None:
        agent = MagicMock()
        agent.ainvoke = AsyncMock(return_value={"ok": True})
        runtime = DeepAgentRuntime(agent=agent, checkpointer=MagicMock(), thread_id="thread-1")

        result = await runtime.resume(
            decision="approve",
            tool_name="write_file",
            thread_id="thread-1",
        )

        assert result == {"ok": True}
        command = agent.ainvoke.await_args.args[0]
        assert command.resume == {"decisions": [{"type": "approve"}]}

    @pytest.mark.asyncio
    async def test_astream_resume_events_uses_command_resume(self) -> None:
        agent = MagicMock()

        async def _astream(*args, **kwargs):
            yield ((AIMessageChunk(content="ok"), {}), {})

        agent.astream = _astream
        runtime = DeepAgentRuntime(agent=agent, checkpointer=MagicMock(), thread_id="thread-1")

        events = [
            event
            async for event in runtime.astream_resume_events(
                decision="approve",
                tool_name="write_file",
                thread_id="thread-1",
            )
        ]

        decision_event = next(event for event in events if isinstance(event, HitlDecisionEvent))
        assert decision_event.decision == "approve"
        assert decision_event.tool_name == "write_file"

    @pytest.mark.asyncio
    async def test_astream_resume_events_emits_redacted_edit_decision(self) -> None:
        agent = MagicMock()

        async def _astream(*args, **kwargs):
            yield ((AIMessageChunk(content="ok"), {}), {})

        agent.astream = _astream
        runtime = DeepAgentRuntime(
            agent=agent,
            checkpointer=MagicMock(),
            thread_id="thread-1",
            context=CognitionContext.from_scope(
                {"tenant": "acme", "project": "ios"},
                session_id="session-1",
                thread_id="thread-1",
            ),
        )

        events = [
            event
            async for event in runtime.astream_resume_events(
                decision="edit",
                tool_name="write_file",
                args={"path": "secret.py", "content": "super sensitive"},
                thread_id="thread-1",
            )
        ]

        decision_event = next(event for event in events if isinstance(event, HitlDecisionEvent))
        assert decision_event.decision == "edit"
        assert decision_event.tool_name == "write_file"
        assert decision_event.session_id == "session-1"
        assert decision_event.run_id == "thread-1"
        assert decision_event.scope_keys == ["project", "tenant"]
        assert decision_event.edited_arg_keys == ["content", "path"]
        assert "super sensitive" not in str(decision_event)
        assert "acme" not in str(decision_event)

    @pytest.mark.asyncio
    async def test_astream_resume_events_emits_reject_message_presence_only(self) -> None:
        agent = MagicMock()

        async def _astream(*args, **kwargs):
            yield ((AIMessageChunk(content="ok"), {}), {})

        agent.astream = _astream
        runtime = DeepAgentRuntime(agent=agent, checkpointer=MagicMock(), thread_id="thread-1")

        events = [
            event
            async for event in runtime.astream_resume_events(
                decision="reject",
                tool_name="execute",
                args={"message": "Do not run this command"},
                thread_id="thread-1",
            )
        ]

        decision_event = next(event for event in events if isinstance(event, HitlDecisionEvent))
        assert decision_event.decision == "reject"
        assert decision_event.has_rejection_message is True
        assert "Do not run this command" not in str(decision_event)
