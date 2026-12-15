"""Regression tests for three streaming bugs fixed in v0.2.1.

Bug 1 — done event fires twice:
    DeepAgentRuntime.astream_events() yields DoneEvent at the end of its
    generator. DeepAgentStreamingService was re-yielding it (pass-through)
    then emitting its own second DoneEvent. Callers received two done signals.

Bug 2 — content in done payload doubled:
    Both on_chat_model_stream AND on_chain_stream/model fired for every
    LangGraph streaming token, causing every token to be emitted twice as a
    TokenEvent. accumulated_content therefore contained the full response
    concatenated with itself.

Bug 3 — model in usage event reports gpt-4o regardless of provider:
    UsageEvent(model=llm_settings.llm_model) always read the generic
    llm_model field (default "gpt-4o"). Bedrock users set
    COGNITION_BEDROCK_MODEL_ID, not COGNITION_LLM_MODEL, so their actual
    model ID was never reflected in usage events.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from server.app.agent.runtime import (
    ArtifactEvent,
    DoneEvent,
    ErrorEvent,
    ModelUsageEvent,
    StructuredResponseEvent,
    TokenEvent,
    UsageEvent,
)
from server.app.models import RunStatus, Session, SessionConfig, SessionRun, SessionStatus
from server.app.protocols.a2a.a2ui import (
    A2UI_EXTENSION_URI,
    A2UI_MEDIA_TYPE,
    BASIC_CATALOG_ID,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_settings(
    provider: str = "mock",
    model: str = "mock-model",
    bedrock_model_id: str = "anthropic.claude-3-5-sonnet-20241022-v2:0",
) -> MagicMock:
    """Build a minimal mock Settings object.

    provider/model/bedrock_model_id are now in ConfigRegistry (not Settings).
    The streaming service resolves LLM config from ConfigRegistry + session config,
    so Settings only needs to carry infrastructure fields (persistence, sandbox, etc.)
    that create_storage_backend reads.
    """
    from server.app.settings import Settings

    s = MagicMock(spec=Settings)
    s.outbound_a2a_enabled = False
    # These remain in Settings (infrastructure config)
    s.persistence_backend = "memory"
    s.workspace_path = Path("/tmp/ws")
    return s


def _make_session(
    provider: Literal["openai", "bedrock", "mock", "openai_compatible"] = "mock",
    model: str = "mock-model",
) -> Session:
    return Session(
        id="sess-stream-test",
        agent_name="default",
        workspace_path="/tmp/ws",
        title="Stream Test",
        thread_id="thread-stream-test",
        status=SessionStatus.ACTIVE,
        config=SessionConfig(provider=provider, model=model),
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
    )


def _make_run(session: Session, metadata: dict[str, Any] | None = None) -> SessionRun:
    return SessionRun(
        id="run-stream-test",
        session_id=session.id,
        thread_id=session.thread_id,
        status=RunStatus.ACTIVE,
        effective_scope={},
        attempt=1,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        metadata=metadata or {},
    )


async def _runtime_events(*events: Any) -> AsyncGenerator[Any, None]:
    """Async generator that yields the provided events, mimicking the runtime."""
    for event in events:
        yield event


def _make_mock_runtime(*events: Any) -> MagicMock:
    """Build a MagicMock DeepAgentRuntime that streams the given events."""
    mock_runtime = MagicMock()
    mock_runtime.astream_events = MagicMock(
        side_effect=lambda *_args, **_kwargs: _runtime_events(*events)
    )
    return mock_runtime


def _stream_patches(mock_runtime: MagicMock, session: Any = None) -> tuple:
    """Return the standard set of patches needed to drive stream_response in isolation.

    Args:
        mock_runtime: The mock DeepAgentRuntime to use.
        session: Optional Session whose config values should be returned by _resolve_model.
                 If None, uses safe defaults (mock/mock-model).
    """
    provider = "mock"
    model_id = "mock-model"
    recursion_limit = 100

    if session is not None and session.config is not None:
        if session.config.provider:
            provider = session.config.provider
        if session.config.model:
            model_id = session.config.model
        if session.config.recursion_limit is not None:
            recursion_limit = session.config.recursion_limit

    created = MagicMock()
    created.agent.aget_state = AsyncMock(return_value=MagicMock(interrupts=()))
    mock_storage = MagicMock()
    mock_storage.get_session = AsyncMock(return_value=session)
    mock_storage.get_checkpointer = AsyncMock(return_value=MagicMock())

    return (
        patch(
            "server.app.llm.deep_agent_service.DeepAgentRuntime",
            return_value=mock_runtime,
        ),
        # Patch _resolve_model so tests don't need real provider credentials.
        # Returns (model_instance, provider, model_id, recursion_limit).
        patch(
            "server.app.llm.deep_agent_service.DeepAgentStreamingService._resolve_model",
            new_callable=AsyncMock,
            return_value=(MagicMock(), provider, model_id, recursion_limit),
        ),
        patch(
            "server.app.llm.deep_agent_service.create_cognition_agent",
            new_callable=AsyncMock,
            return_value=created,
        ),
        patch(
            "server.app.storage.factory.create_storage_backend",
            return_value=mock_storage,
        ),
    )


async def _collect(service: Any, session: Session) -> list[Any]:
    """Drive stream_response and return all events."""
    collected: list[Any] = []
    async for event in service.stream_response(
        session_id=session.id,
        thread_id=session.thread_id,
        project_path=session.workspace_path,
        content="hello",
    ):
        collected.append(event)
    return collected


async def _collect_with_run(service: Any, session: Session, run_id: str) -> list[Any]:
    """Drive stream_response for a pinned run and return all events."""
    collected: list[Any] = []
    async for event in service.stream_response(
        session_id=session.id,
        thread_id=session.thread_id,
        project_path=session.workspace_path,
        content="hello",
        run_id=run_id,
    ):
        collected.append(event)
    return collected


async def _runtime_raises(exc: Exception) -> AsyncGenerator[Any, None]:
    if False:
        yield None
    raise exc


async def _runtime_never_finishes() -> AsyncGenerator[Any, None]:
    """Model a provider stream that opens but never terminates."""
    if False:
        yield None
    await asyncio.Event().wait()


# ---------------------------------------------------------------------------
# Bug 1 — exactly one DoneEvent reaches the caller
# ---------------------------------------------------------------------------


class TestExactlyOneDoneEvent:
    """The service must emit exactly one DoneEvent regardless of what the runtime yields."""

    @pytest.mark.asyncio
    async def test_single_done_when_runtime_yields_done(self):
        """Runtime yields DoneEvent → service absorbs it, emits its own → caller gets one."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        mock_runtime = _make_mock_runtime(TokenEvent(content="hello"), DoneEvent())
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        done_events = [e for e in collected if isinstance(e, DoneEvent)]
        assert len(done_events) == 1, (
            f"Expected exactly 1 DoneEvent, got {len(done_events)}. "
            f"Sequence: {[type(e).__name__ for e in collected]}"
        )

    @pytest.mark.asyncio
    async def test_single_done_when_runtime_yields_no_done(self):
        """Even if the runtime emits no DoneEvent, the service still emits exactly one."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        mock_runtime = _make_mock_runtime(TokenEvent(content="world"))
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        done_events = [e for e in collected if isinstance(e, DoneEvent)]
        assert len(done_events) == 1

    @pytest.mark.asyncio
    async def test_done_is_last_event(self):
        """DoneEvent must be the final event in the stream (after UsageEvent)."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        mock_runtime = _make_mock_runtime(TokenEvent(content="hi"), DoneEvent())
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        assert isinstance(collected[-1], DoneEvent), (
            f"Last event should be DoneEvent, got {type(collected[-1]).__name__}"
        )

    @pytest.mark.asyncio
    async def test_structured_artifact_passes_through_shared_service(self):
        """Structured runtime output must reach native and protocol adapters."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        artifact = ArtifactEvent(
            artifact_id="structured-response",
            name="structured-response",
            kind="data",
            value={"answer": 42},
            media_type="application/json",
        )
        mock_runtime = _make_mock_runtime(artifact, DoneEvent())
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        assert artifact in collected

    @pytest.mark.asyncio
    async def test_a2ui_structured_response_becomes_text_and_data_artifact(self):
        """A2UI typed runtime output is projected as text plus an A2UI artifact."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        run = _make_run(
            session,
            metadata={
                "a2ui": {
                    "extension_uri": A2UI_EXTENSION_URI,
                    "catalog_ids": [BASIC_CATALOG_ID],
                    "catalog_digests": {BASIC_CATALOG_ID: "digest"},
                }
            },
        )
        mock_runtime = _make_mock_runtime(
            TokenEvent(content='{"messages": "intermediate model text"}'),
            StructuredResponseEvent(
                value={
                    "text": "Here is a surface.",
                    "messages": [
                        {
                            "version": "v1.0",
                            "createSurface": {
                                "surfaceId": "main",
                                "catalogId": BASIC_CATALOG_ID,
                            },
                        },
                        {
                            "version": "v1.0",
                            "updateComponents": {
                                "surfaceId": "main",
                                "components": [
                                    {
                                        "id": "root",
                                        "component": "Text",
                                        "text": "Hello from A2UI",
                                    }
                                ],
                            },
                        },
                    ],
                }
            ),
            DoneEvent(),
        )
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_run = AsyncMock(return_value=run)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect_with_run(service, session, run.id)

        token_events = [event for event in collected if isinstance(event, TokenEvent)]
        assert [event.content for event in token_events] == ["Here is a surface."]
        artifacts = [event for event in collected if isinstance(event, ArtifactEvent)]
        assert len(artifacts) == 1
        artifact = artifacts[0]
        assert artifact.kind == "data"
        assert artifact.media_type == A2UI_MEDIA_TYPE
        assert artifact.extensions == (A2UI_EXTENSION_URI,)
        assert isinstance(artifact.value, list)
        assert artifact.value[0]["version"] == "v1.0"

    @pytest.mark.asyncio
    async def test_a2ui_invalid_structured_response_is_rejected(self):
        """Invalid A2UI structured output yields a bounded error event."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        run = _make_run(
            session,
            metadata={
                "a2ui": {
                    "extension_uri": A2UI_EXTENSION_URI,
                    "catalog_ids": [BASIC_CATALOG_ID],
                    "catalog_digests": {BASIC_CATALOG_ID: "digest"},
                }
            },
        )
        mock_runtime = _make_mock_runtime(
            StructuredResponseEvent(
                value={
                    "text": "bad",
                    "messages": [{"version": "v1.0", "kind": "legacy"}],
                }
            ),
            DoneEvent(),
        )
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_run = AsyncMock(return_value=run)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect_with_run(service, session, run.id)

        errors = [event for event in collected if isinstance(event, ErrorEvent)]
        assert len(errors) == 1
        assert errors[0].code == "A2UI_OUTPUT_INVALID"
        assert not any(isinstance(event, ArtifactEvent) for event in collected)
        assert mock_runtime.astream_events.call_count == 2

    @pytest.mark.asyncio
    async def test_a2ui_invalid_structured_response_gets_one_repair_attempt(self):
        """A2UI structured output can be repaired once before it reaches the client."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        run = _make_run(
            session,
            metadata={
                "a2ui": {
                    "extension_uri": A2UI_EXTENSION_URI,
                    "catalog_ids": [BASIC_CATALOG_ID],
                    "catalog_digests": {BASIC_CATALOG_ID: "digest"},
                }
            },
        )
        mock_runtime = MagicMock()
        mock_runtime.astream_events = MagicMock(
            side_effect=[
                _runtime_events(
                    StructuredResponseEvent(
                        value={
                            "text": "bad",
                            "messages": [{"version": "v1.0", "kind": "legacy"}],
                        }
                    ),
                    DoneEvent(),
                ),
                _runtime_events(
                    StructuredResponseEvent(
                        value={
                            "text": "Repaired surface.",
                            "messages": [
                                {
                                    "version": "v1.0",
                                    "createSurface": {
                                        "surfaceId": "main",
                                        "catalogId": BASIC_CATALOG_ID,
                                    },
                                }
                            ],
                        }
                    ),
                    DoneEvent(),
                ),
            ]
        )
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_run = AsyncMock(return_value=run)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect_with_run(service, session, run.id)

        assert mock_runtime.astream_events.call_count == 2
        assert not any(isinstance(event, ErrorEvent) for event in collected)
        token_events = [event for event in collected if isinstance(event, TokenEvent)]
        assert [event.content for event in token_events] == ["Repaired surface."]
        artifacts = [event for event in collected if isinstance(event, ArtifactEvent)]
        assert len(artifacts) == 1
        assert artifacts[0].media_type == A2UI_MEDIA_TYPE


# ---------------------------------------------------------------------------
# Bug 2 — accumulated content is not doubled
# ---------------------------------------------------------------------------


class TestContentNotDoubled:
    """Tokens must be emitted exactly once; accumulated content must equal the response."""

    @pytest.mark.asyncio
    async def test_token_count_matches_runtime_output(self):
        """Each token from the runtime produces exactly one TokenEvent downstream."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        tokens = ["Hello", ", ", "world", "!"]
        session = _make_session()
        mock_runtime = _make_mock_runtime(
            *[TokenEvent(content=t) for t in tokens],
            DoneEvent(),
        )
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        token_events = [e for e in collected if isinstance(e, TokenEvent)]
        assert len(token_events) == len(tokens), (
            f"Expected {len(tokens)} TokenEvents, got {len(token_events)}"
        )
        accumulated = "".join(e.content for e in token_events)
        assert accumulated == "Hello, world!", (
            f"Content doubled or otherwise wrong: {accumulated!r}"
        )

    @pytest.mark.asyncio
    async def test_usage_event_uses_provider_metadata_not_output_text(self):
        """output_tokens comes from provider metadata, not streamed text length."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        mock_runtime = _make_mock_runtime(
            TokenEvent(content="Hello"),
            TokenEvent(content="World"),
            ModelUsageEvent(
                call_id="call-1",
                provider="mock",
                model="mock-model",
                usage_metadata={
                    "input_tokens": 12,
                    "output_tokens": 3,
                    "total_tokens": 15,
                },
            ),
            DoneEvent(),
        )
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        usage_events = [e for e in collected if isinstance(e, UsageEvent)]
        assert len(usage_events) == 1
        assert usage_events[0].status == "complete"
        assert usage_events[0].input_tokens == 12
        assert usage_events[0].output_tokens == 3
        assert usage_events[0].total_tokens == 15
        assert usage_events[0].estimated_cost is None

    @pytest.mark.asyncio
    async def test_usage_event_unavailable_without_provider_metadata(self):
        """Missing provider metadata remains unavailable instead of estimated."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        mock_runtime = _make_mock_runtime(
            TokenEvent(content="Hello"),
            TokenEvent(content="World"),
            DoneEvent(),
        )
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        usage_events = [e for e in collected if isinstance(e, UsageEvent)]
        assert len(usage_events) == 1
        assert usage_events[0].status == "unavailable"
        assert usage_events[0].input_tokens is None
        assert usage_events[0].output_tokens is None
        assert usage_events[0].estimated_cost is None
        assert usage_events[0].unreported_model_calls == 1


# ---------------------------------------------------------------------------
# Bug 3 — model in UsageEvent reflects actual provider model, not gpt-4o default
# ---------------------------------------------------------------------------


class TestUsageEventModelField:
    """UsageEvent.model must report the actual model ID used, not the llm_model default."""

    @pytest.mark.asyncio
    async def test_session_model_in_usage_event(self):
        """UsageEvent.model must reflect the session's model config, not a hardcoded default."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        # Use a custom model name to verify it's reflected in UsageEvent
        custom_model = "custom-test-model-v1"
        settings = _make_settings()
        session = _make_session(provider="mock", model=custom_model)
        mock_runtime = _make_mock_runtime(TokenEvent(content="hi"), DoneEvent())
        service = DeepAgentStreamingService(settings)
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        usage_events = [e for e in collected if isinstance(e, UsageEvent)]
        assert len(usage_events) == 1
        assert usage_events[0].model == custom_model, (
            f"Expected model={custom_model!r}, got {usage_events[0].model!r}. "
            "UsageEvent.model must reflect the session's model configuration."
        )

    @pytest.mark.asyncio
    async def test_mock_model_in_usage_event(self):
        """UsageEvent.model must reflect the actual model used in the session."""
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        settings = _make_settings()
        session = _make_session(provider="mock", model="gpt-4o-mini")
        mock_runtime = _make_mock_runtime(TokenEvent(content="hi"), DoneEvent())
        service = DeepAgentStreamingService(settings)
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        usage_events = [e for e in collected if isinstance(e, UsageEvent)]
        assert len(usage_events) == 1
        assert usage_events[0].model == "gpt-4o-mini"


class TestRuntimeErrorsSurface:
    """Runtime failures should emit explicit error events instead of silent completion."""

    @pytest.mark.asyncio
    async def test_runtime_exception_yields_error_event(self):
        from server.app.llm.deep_agent_service import DeepAgentStreamingService

        session = _make_session()
        mock_runtime = MagicMock()
        mock_runtime.astream_events = MagicMock(
            return_value=_runtime_raises(RuntimeError("graph blew up"))
        )
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with p1, p2, p3, p4:
            collected = await _collect(service, session)

        error_events = [e for e in collected if getattr(e, "code", None) == "STREAMING_ERROR"]
        assert len(error_events) == 1
        assert "graph blew up" in error_events[0].message


class TestExecutionTimeout:
    """Configured agent deadlines must terminate stalled provider streams."""

    @pytest.mark.asyncio
    async def test_timeout_aborts_runtime_and_emits_stable_error(self):
        from server.app.agent.definition import AgentConfig, AgentDefinition
        from server.app.llm.deep_agent_service import (
            DeepAgentStreamingService,
            ResolvedAgentConfig,
        )

        session = _make_session()
        mock_runtime = MagicMock()
        mock_runtime.astream_events = MagicMock(return_value=_runtime_never_finishes())
        mock_runtime.abort = AsyncMock(return_value=True)
        service = DeepAgentStreamingService(_make_settings())
        service.storage_backend = MagicMock()
        service.storage_backend.get_session = AsyncMock(return_value=session)
        service.storage_backend.get_checkpointer = AsyncMock(return_value=MagicMock())
        service.storage_backend.get_store = AsyncMock(return_value=MagicMock())

        agent_definition = AgentDefinition(
            name="timeout-agent",
            system_prompt="Remain bounded",
            config=AgentConfig(timeout_seconds=0.01),
        )
        resolved = ResolvedAgentConfig(agent_def=agent_definition)
        p1, p2, p3, p4 = _stream_patches(mock_runtime, session)
        with (
            p1,
            p2,
            p3,
            p4,
            patch.object(
                service,
                "_resolve_agent_config",
                new=AsyncMock(return_value=(resolved, [])),
            ),
        ):
            collected = await _collect(service, session)

        timeout_events = [
            event
            for event in collected
            if isinstance(event, ErrorEvent) and event.code == "EXECUTION_TIMEOUT"
        ]
        assert len(timeout_events) == 1
        assert "0.01 second deadline" in timeout_events[0].message
        mock_runtime.abort.assert_awaited_once_with(session.thread_id)
        assert not any(isinstance(event, DoneEvent) for event in collected)


@pytest.mark.asyncio
async def test_checkpoint_read_error_cannot_fall_through_to_new_execution() -> None:
    """An unreadable checkpoint could hold a pending peer effect."""
    from server.app.llm.deep_agent_service import DeepAgentStreamingService

    session = _make_session()
    runtime = _make_mock_runtime(TokenEvent(content="unexpected"), DoneEvent())
    service = DeepAgentStreamingService(_make_settings())
    store = MagicMock()
    store.get_session = AsyncMock(return_value=session)
    store.get_checkpointer = AsyncMock(return_value=MagicMock())
    store.get_store = AsyncMock(return_value=MagicMock())
    service.storage_backend = store
    p1, p2, p3, p4 = _stream_patches(runtime, session)
    with p1, p2, p3 as create_agent, p4:
        create_agent.return_value.agent.aget_state.side_effect = OSError("checkpoint unavailable")
        events = await _collect(service, session)
    assert any(isinstance(e, ErrorEvent) and e.code == "STREAMING_ERROR" for e in events)
    assert not any(isinstance(e, DoneEvent) for e in events)
    runtime.astream_events.assert_not_called()
