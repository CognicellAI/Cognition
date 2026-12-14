"""AgentRuntime protocol and DeepAgentRuntime implementation.

This module defines the AgentRuntime protocol and provides a DeepAgentRuntime
wrapper that implements it using the Deep Agents graph compiled by
cognition_agent.py.

Streaming uses LangGraph's native astream() v2 format with
stream_mode=["messages", "updates", "custom"] and subgraphs=True, replacing
the previous brittle astream_events() callback-event parser.

Layer: 4 (Agent Runtime)

Architecture:
- AgentRuntime: Protocol defining the runtime interface
- DeepAgentRuntime: Concrete implementation wrapping Deep Agents
- create_agent_runtime(): Factory function for creating runtimes
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast, runtime_checkable
from uuid import uuid4

import structlog
from pydantic import BaseModel

logger = structlog.get_logger(__name__)

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphInterrupt
from langgraph.types import Command

from server.app.agent.cognition_agent import (
    CognitionAgentParams,
    CognitionContext,
    create_cognition_agent,
)
from server.app.agent.definition import AgentDefinition
from server.app.agent.outbound_a2a import PEER_INTERRUPTS
from server.app.observability import (
    HITL_DECISION_COUNT,
    add_span_event,
    agent_run_trace_context,
    langchain_metrics_callbacks,
)
from server.app.settings import Settings, get_settings
from server.app.storage.artifact_store import ArtifactStore
from server.app.storage.config_store import ConfigStore
from server.app.storage.factory import create_storage_backend
from server.app.telemetry import operation

# ============================================================================
# Content normalisation
# ============================================================================


def _content_to_str(content: str | list | None) -> str:
    """Normalise LangChain message content to a plain string.

    LangChain's ``BaseMessage.content`` is typed ``str | list[str | dict]``.
    Different providers (and different events within the same provider) use
    different formats:

    * OpenAI / OpenAI-compatible: plain ``str`` for every delta.
    * Bedrock Converse — *first* delta in a block:
        ``[{"type": "text", "text": "J", "index": 0}]``  (has "type")
    * Bedrock Converse — *subsequent* deltas in the same block:
        ``[{"text": "ello", "index": 0}]``               (no "type" key!)
    * Bedrock Converse — stop / metadata events:
        ``""`` or ``[]``

    ``BaseMessage.text`` only extracts blocks where ``block["type"] == "text"``,
    so it silently drops every Bedrock delta after the first one in each block.
    This function handles all cases, including blocks that carry ``"text"``
    without a ``"type"`` key.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    # Accept blocks with OR without a "type" key — both appear
                    # in real Bedrock streaming output.
                    parts.append(text)
        return "".join(parts)
    return str(content)


# ============================================================================
# Canonical Event Types
# ============================================================================
# These event types are the single source of truth for agent runtime events.
# They are used across:
# - Agent runtime (this file)
# - Deep agent service streaming
# - API layer serialization (converted to Pydantic models in api/models.py)


@dataclass
class AgentEvent:
    """Base class for agent runtime events."""

    pass


@dataclass
class TokenEvent(AgentEvent):
    """Streaming token from the LLM.

    ``content`` is always a plain ``str``. The ``__post_init__`` coerces any
    ``str | list[str | dict]`` value (the raw LangChain content type) to str
    at construction time, so every downstream consumer is guaranteed a string
    regardless of which provider emitted the chunk.
    """

    content: str

    def __post_init__(self) -> None:
        # LangChain's BaseMessage.content is typed `str | list[str | dict]`.
        # Providers such as Bedrock return list[dict] deltas during streaming,
        # often WITHOUT a "type" key (e.g. [{"text": "J", "index": 0}]).
        # BaseMessage.text only matches {"type": "text"} blocks, so it silently
        # drops most Bedrock deltas. _content_to_str handles all known formats.
        if not isinstance(self.content, str):
            self.content = _content_to_str(self.content)


@dataclass
class ToolCallEvent(AgentEvent):
    """Tool call requested by the agent."""

    name: str
    args: dict[str, Any]
    tool_call_id: str


@dataclass
class ToolResultEvent(AgentEvent):
    """Result of tool execution."""

    tool_call_id: str
    output: str
    exit_code: int = 0


@dataclass
class ToolSafetyEvent(AgentEvent):
    """Tool safety/audit signal emitted by Cognition middleware."""

    action: str
    tool_name: str
    tool_call_id: str | None = None
    fields: list[str] = field(default_factory=list)
    overwritten_fields: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    message: str | None = None
    session_id: str | None = None
    run_id: str | None = None
    scope_keys: list[str] = field(default_factory=list)


@dataclass
class ContextEvent(AgentEvent):
    """Context policy, budget, and lifecycle signal.

    Context events intentionally expose counts, policy knobs, and scope key
    names only. They must not include raw message content or raw scope values.
    """

    action: str
    session_id: str | None = None
    run_id: str | None = None
    scope_keys: list[str] = field(default_factory=list)
    policy: dict[str, Any] = field(default_factory=dict)
    input_tokens: int | None = None
    output_tokens: int | None = None
    message_count: int | None = None
    retained_messages: int | None = None
    evicted_messages: int | None = None
    summarized_messages: int | None = None
    offloaded_messages: int | None = None
    summary_id: str | None = None
    artifact_id: str | None = None


@dataclass
class StatusEvent(AgentEvent):
    """Agent status update."""

    status: str


@dataclass
class DoneEvent(AgentEvent):
    """Stream completion signal."""

    # ISSUE-019: Include message_id so clients can correlate with persisted message
    message_id: str | None = None


@dataclass
class DirectMessageEvent(AgentEvent):
    """A message-only response that does not expose a task to the caller."""

    content: str
    media_type: str = "text/plain"


@dataclass
class StructuredResponseEvent(AgentEvent):
    """Typed final structured response produced by the agent runtime."""

    value: Any


@dataclass
class ArtifactEvent(AgentEvent):
    """Protocol-neutral task artifact or artifact chunk."""

    artifact_id: str
    name: str
    kind: Literal["text", "data", "raw", "url"]
    value: Any
    media_type: str | None = None
    filename: str | None = None
    description: str | None = None
    extensions: tuple[str, ...] = ()
    append: bool = False
    last_chunk: bool = True


@dataclass
class ErrorEvent(AgentEvent):
    """Error during execution."""

    message: str
    code: str = "ERROR"


@dataclass
class RejectedEvent(AgentEvent):
    """Agent rejected the requested task without executing it."""

    reason: str = "Rejected"


@dataclass
class UsageEvent(AgentEvent):
    """Token usage information."""

    type: Literal["usage"] = "usage"
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost: float | None = None
    provider: str | None = None
    model: str | None = None
    source: str = "provider_usage_metadata"
    status: Literal["complete", "partial", "unavailable"] = "unavailable"
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    model_calls: int = 0
    reported_model_calls: int = 0
    unreported_model_calls: int = 0
    by_model: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ModelUsageEvent(AgentEvent):
    """Internal provider usage metadata observed on a LangChain model message."""

    call_id: str
    provider: str | None = None
    model: str | None = None
    usage_metadata: dict[str, Any] | None = None


@dataclass
class PlanningEvent(AgentEvent):
    """Agent is creating a plan for multi-step task."""

    todos: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class StepCompleteEvent(AgentEvent):
    """A step in the plan has been completed."""

    step_number: int
    total_steps: int
    description: str


@dataclass
class InterruptEvent(AgentEvent):
    """Deep Agents is waiting for human/external approval before resuming a tool."""

    tool_call_id: str
    tool_name: str
    args: dict[str, Any]
    session_id: str | None = None
    action_requests: list[dict[str, Any]] = field(default_factory=list)
    kind: str = "input_required"


@dataclass
class HitlDecisionEvent(AgentEvent):
    """Human-in-the-loop decision applied to resume an interrupted run."""

    decision: str
    tool_name: str
    session_id: str | None = None
    run_id: str | None = None
    scope_keys: list[str] = field(default_factory=list)
    edited_arg_keys: list[str] = field(default_factory=list)
    has_rejection_message: bool = False


@dataclass
class SandboxLifecycleEvent(AgentEvent):
    """Sandbox backend lifecycle transition.

    Emitted during sandbox: provision, verification, execution,
    cleanup, and teardown.
    """

    sandbox_id: str
    phase: str  # provisioned, runtime_snapshot, launch_*, healthcheck_*, teardown_*
    sandbox_backend: str  # local, docker, kubernetes, aws_lambda_microvm
    duration_ms: float | None = None
    exit_code: int | None = None
    is_warm_pool_hit: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DelegationEvent(AgentEvent):
    """Agent is delegating to a sub-agent."""

    from_agent: str
    to_agent: str
    task: str


@dataclass
class HeartbeatEvent(AgentEvent):
    """Periodic heartbeat indicating the run is alive and making progress.

    Emitted during long-running tool/model/sandbox operations at a
    configurable interval. Helps clients distinguish between active work
    and a stalled/dead connection.
    """

    step_label: str | None = None
    last_model_call: str | None = None
    last_tool_call: str | None = None
    active_subagent_count: int = 0
    sandbox_ready: bool = False


@dataclass
class RunStateEvent(AgentEvent):
    """Run lifecycle state transition.

    Emitted when the run enters a new status: queued, starting, active,
    paused, stalled, aborting, aborted, failed, done, expired.
    """

    from_status: str
    to_status: str
    reason: str | None = None
    timestamp: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CallbackEvent(AgentEvent):
    """Durable callback/webhook delivery status event.

    Emitted when a callback is queued, sent, retried, or exhausted.
    Independent of whether the initiating SSE client stays connected.
    """

    callback_id: str
    url: str
    status: str  # sent | failed | retrying | exhausted
    attempt: int = 1
    response_status: int | None = None
    error_message: str | None = None


# Union type for all events
StreamEvent = (
    TokenEvent
    | ToolCallEvent
    | ToolResultEvent
    | ToolSafetyEvent
    | ContextEvent
    | StatusEvent
    | DoneEvent
    | DirectMessageEvent
    | StructuredResponseEvent
    | ArtifactEvent
    | ErrorEvent
    | RejectedEvent
    | UsageEvent
    | ModelUsageEvent
    | PlanningEvent
    | StepCompleteEvent
    | InterruptEvent
    | HitlDecisionEvent
    | DelegationEvent
    | HeartbeatEvent
    | RunStateEvent
    | CallbackEvent
    | SandboxLifecycleEvent
)


def _normalize_todo_item(item: Any) -> dict[str, Any]:
    """Normalize a Deep Agents todo item to a dict for SSE/state diffing."""
    if hasattr(item, "model_dump"):
        data = item.model_dump()
    elif isinstance(item, Mapping):
        data = dict(item)
    else:
        data = {"content": str(item)}

    if "content" not in data and "task" in data:
        data["content"] = data["task"]
    return cast(dict[str, Any], data)


def _extract_todos_from_update(update: Any) -> list[dict[str, Any]] | None:
    """Extract todo state from a LangGraph updates-mode chunk."""
    if not isinstance(update, Mapping):
        return None

    for state_update in update.values():
        if not isinstance(state_update, Mapping):
            continue
        todos = state_update.get("todos")
        if isinstance(todos, list):
            return [_normalize_todo_item(todo) for todo in todos]
    return None


def _extract_summarization_event_from_update(update: Any) -> Mapping[str, Any] | None:
    """Extract Deep Agents summarization state from an updates-mode chunk."""
    if not isinstance(update, Mapping):
        return None

    candidates: list[Any] = [update]
    candidates.extend(value for value in update.values() if isinstance(value, Mapping))
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        event = candidate.get("_summarization_event")
        if isinstance(event, Mapping):
            return event
    return None


def _extract_interrupt_requests_from_update(update: Any) -> list[dict[str, Any]] | None:
    """Extract interrupt action requests from updates/value chunks."""
    if not isinstance(update, Mapping):
        return None

    interrupts = update.get("__interrupt__")
    if not isinstance(interrupts, tuple | list):
        return None

    requests: list[dict[str, Any]] = []
    for interrupt in interrupts:
        value = getattr(interrupt, "value", interrupt)
        if not isinstance(value, Mapping):
            continue
        if value.get("kind") in PEER_INTERRUPTS:
            requests.append(
                {
                    "kind": value["kind"],
                    "id": getattr(interrupt, "id", None),
                    "name": "a2a_peer_send",
                    "args": dict(value),
                }
            )
            continue
        action_requests = value.get("action_requests")
        review_configs = value.get("review_configs") or []
        if not isinstance(action_requests, list):
            continue
        for idx, action_request in enumerate(action_requests):
            if not isinstance(action_request, Mapping):
                continue
            request = dict(action_request)
            request["id"] = getattr(interrupt, "id", None)
            review_config = review_configs[idx] if idx < len(review_configs) else None
            if isinstance(review_config, Mapping):
                request["review_config"] = dict(review_config)
            requests.append(request)
    return requests or None


def _todo_description(todo: Mapping[str, Any]) -> str:
    """Return the human-readable todo description."""
    content = todo.get("content") or todo.get("task") or todo.get("description")
    return str(content) if content is not None else ""


def _todo_is_completed(todo: Mapping[str, Any]) -> bool:
    """Return whether a todo is completed."""
    status = todo.get("status")
    if isinstance(status, str):
        return status == "completed"
    return bool(todo.get("completed", False))


def _completed_step_events(
    previous_todos: list[dict[str, Any]],
    current_todos: list[dict[str, Any]],
) -> list[StepCompleteEvent]:
    """Diff two todo lists and emit step completion events."""
    previous_by_description = {
        _todo_description(todo): _todo_is_completed(todo) for todo in previous_todos
    }
    total_steps = len(current_todos)
    events: list[StepCompleteEvent] = []
    for index, todo in enumerate(current_todos, start=1):
        description = _todo_description(todo)
        if not description:
            continue
        is_completed = _todo_is_completed(todo)
        was_completed = previous_by_description.get(description, False)
        if is_completed and not was_completed:
            events.append(
                StepCompleteEvent(
                    step_number=index,
                    total_steps=total_steps,
                    description=description,
                )
            )
    return events


def _extract_interrupt_requests(exc: GraphInterrupt) -> list[dict[str, Any]]:
    """Extract human-in-the-loop tool approval requests from GraphInterrupt."""
    requests: list[dict[str, Any]] = []
    for interrupt in getattr(exc, "interrupts", ()):
        value = getattr(interrupt, "value", interrupt)
        if not isinstance(value, Mapping):
            continue
        action_requests = value.get("action_requests")
        review_configs = value.get("review_configs") or []
        if not isinstance(action_requests, list):
            continue
        for idx, action_request in enumerate(action_requests):
            if not isinstance(action_request, Mapping):
                continue
            review_config = review_configs[idx] if idx < len(review_configs) else None
            request = dict(action_request)
            if isinstance(review_config, Mapping):
                request["review_config"] = dict(review_config)
            requests.append(request)
    return requests


def _runtime_context_value(context: Any, field_name: str) -> Any:
    if context is None:
        return None
    if isinstance(context, Mapping):
        return context.get(field_name)
    return getattr(context, field_name, None)


def _message_usage_metadata(message: Any) -> dict[str, Any] | None:
    usage_metadata = getattr(message, "usage_metadata", None)
    if not isinstance(usage_metadata, Mapping):
        return None
    return dict(usage_metadata)


def _message_response_metadata(message: Any) -> Mapping[str, Any]:
    response_metadata = getattr(message, "response_metadata", None)
    if isinstance(response_metadata, Mapping):
        return response_metadata
    return {}


def _metadata_value(metadata: Any, *keys: str) -> str | None:
    if not isinstance(metadata, Mapping):
        return None
    for key in keys:
        value = metadata.get(key)
        if value is not None and str(value):
            return str(value)
    return None


def _model_usage_call_id(message: Any, metadata: Any, ns: tuple[str, ...]) -> str:
    """Return a stable-enough model call id for usage deduplication."""
    message_id = getattr(message, "id", None)
    if message_id:
        return str(message_id)
    response_metadata = _message_response_metadata(message)
    response_id = response_metadata.get("id") or response_metadata.get("response_id")
    if response_id:
        return str(response_id)
    metadata_id = _metadata_value(metadata, "run_id", "ls_run_id", "message_id")
    if metadata_id:
        return metadata_id
    node = _metadata_value(metadata, "langgraph_node", "checkpoint_ns") or "unknown"
    namespace = ".".join(ns) if ns else "main"
    return f"{namespace}:{node}"


def _model_usage_identity(message: Any, metadata: Any) -> tuple[str | None, str | None]:
    response_metadata = _message_response_metadata(message)
    provider = _metadata_value(metadata, "ls_provider", "provider")
    if provider is None and response_metadata.get("provider"):
        provider = str(response_metadata["provider"])
    model = _metadata_value(metadata, "ls_model_name", "model_name", "model", "model_id")
    if model is None and response_metadata.get("model_name"):
        model = str(response_metadata["model_name"])
    if model is None and response_metadata.get("model"):
        model = str(response_metadata["model"])
    if model is None and response_metadata.get("model_id"):
        model = str(response_metadata["model_id"])
    return provider, model


def _hitl_decision_event(
    *,
    context: Any,
    thread_id: str,
    decision: str,
    tool_name: str,
    args: dict[str, Any] | None,
) -> HitlDecisionEvent:
    effective_scope = _runtime_context_value(context, "effective_scope")
    scope_keys = sorted(effective_scope) if isinstance(effective_scope, Mapping) else []
    session_id = _runtime_context_value(context, "session_id")
    run_id = _runtime_context_value(context, "run_id") or thread_id
    edited_arg_keys = sorted(args) if decision == "edit" and isinstance(args, dict) else []
    has_rejection_message = (
        decision == "reject" and isinstance(args, dict) and isinstance(args.get("message"), str)
    )
    event = HitlDecisionEvent(
        decision=decision,
        tool_name=tool_name,
        session_id=str(session_id) if session_id is not None else None,
        run_id=str(run_id) if run_id is not None else None,
        scope_keys=[str(key) for key in scope_keys],
        edited_arg_keys=[str(key) for key in edited_arg_keys],
        has_rejection_message=has_rejection_message,
    )
    _audit_hitl_decision(event)
    return event


def _audit_hitl_decision(event: HitlDecisionEvent) -> None:
    """Record HITL decision logs, metrics, and trace span without sensitive values."""
    logger.info(
        "hitl_decision",
        decision=event.decision,
        tool_name=event.tool_name,
        session_id=event.session_id,
        run_id=event.run_id,
        scope_keys=event.scope_keys,
        edited_arg_keys=event.edited_arg_keys,
        has_rejection_message=event.has_rejection_message,
    )
    HITL_DECISION_COUNT.labels(decision=event.decision).inc()
    add_span_event(
        "cognition.hitl_decision",
        {
            "cognition.hitl.decision": event.decision,
            "tool.name": event.tool_name,
            "session.id": event.session_id or "",
            "cognition.run.id": event.run_id or "",
            "cognition.scope.keys": ",".join(event.scope_keys),
            "cognition.hitl.edited_arg_keys": ",".join(event.edited_arg_keys),
            "cognition.hitl.has_rejection_message": event.has_rejection_message,
        },
    )


@runtime_checkable
class AgentRuntime(Protocol):
    """Protocol defining the agent runtime interface.

    This protocol abstracts the agent execution layer, allowing different
    runtime implementations (Deep Agents, LangGraph, etc.) to be used
    interchangeably.

    Layer: 4 (Agent Runtime)

    Methods:
        astream_events: Stream agent execution events
        ainvoke: Execute agent and return final result
        get_state: Get current agent state
        abort: Cancel current execution
        get_checkpointer: Get checkpoint saver for persistence
    """

    async def astream_events(
        self,
        input_data: str | dict[str, Any] | Command,
        thread_id: str | None = None,
        trace_parent_span: Any | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Stream agent execution events.

        Args:
            input_data: User input (string or structured dict)
            thread_id: Optional thread ID for state persistence

        Yields:
            AgentEvent subclasses representing execution progress
        """
        ...

    async def ainvoke(
        self,
        input_data: str | dict[str, Any],
        thread_id: str | None = None,
        trace_parent_span: Any | None = None,
    ) -> dict[str, Any]:
        """Execute agent and return final result.

        Args:
            input_data: User input (string or structured dict)
            thread_id: Optional thread ID for state persistence

        Returns:
            Final agent state/output
        """
        ...

    async def get_state(self, thread_id: str | None = None) -> dict[str, Any] | None:
        """Get current agent state.

        Args:
            thread_id: Optional thread ID to get state for

        Returns:
            Current state dict or None if not available
        """
        ...

    async def abort(self, thread_id: str | None = None) -> bool:
        """Cancel current execution.

        Args:
            thread_id: Optional thread ID to abort

        Returns:
            True if abort was successful, False otherwise
        """
        ...

    async def get_checkpointer(self) -> BaseCheckpointSaver:
        """Get checkpoint saver for state persistence.

        Returns:
            Configured checkpoint saver instance
        """
        ...


class DeepAgentRuntime:
    """Deep Agents implementation of the AgentRuntime protocol.

    This class wraps the existing Deep Agent from cognition_agent.py
    and provides a clean async interface conforming to the AgentRuntime
    protocol.

    Attributes:
        _agent: The underlying Deep Agent instance
        _checkpointer: Checkpoint saver for state persistence
        _thread_id: Default thread ID for this runtime instance
        _aborted: Set of thread IDs that have been aborted
    """

    def __init__(
        self,
        agent: Any,
        checkpointer: BaseCheckpointSaver,
        thread_id: str | None = None,
        recursion_limit: int = 1000,
        context: Any | None = None,
        trace_parent_span: Any | None = None,
        structured_response_as_artifact: bool = True,
    ):
        """Initialize the DeepAgentRuntime.

        Args:
            agent: The Deep Agent instance from create_cognition_agent
            checkpointer: Checkpoint saver for state persistence
            thread_id: Optional default thread ID
            recursion_limit: Maximum recursion depth for agent ReACT loops
            context: Optional invocation context (e.g. CognitionContext) for
                Store namespace scoping. Forwarded to astream() and ainvoke()
                so that ``runtime.context`` is available inside nodes and
                middleware.
            trace_parent_span: Active Cognition run span to restore at the
                LangGraph invocation boundary.
            structured_response_as_artifact: Publish validated root structured
                results directly, or yield private values to the caller's output policy.
        """
        self._owned_resources: AsyncExitStack | None = None
        self._structured_response_as_artifact = structured_response_as_artifact
        self._agent = agent
        self._checkpointer = checkpointer
        self._thread_id = thread_id
        self._recursion_limit = recursion_limit
        self._aborted: set[str] = set()
        self._pending_steps: dict[str, asyncio.Task[Any]] = {}
        self._context = context
        self._trace_parent_span = trace_parent_span

    async def aclose(self) -> None:
        """Release the dependencies acquired by the embedded factory."""
        if self._owned_resources is not None:
            await self._owned_resources.aclose()

    def _invocation_config(self, thread_id: str) -> dict[str, Any]:
        """Build one LangGraph config with automatic GenAI metric callbacks."""
        config: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": self._recursion_limit,
        }
        callbacks = langchain_metrics_callbacks()
        if callbacks:
            config["callbacks"] = callbacks
        return config

    async def resume(
        self,
        decision: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        thread_id: str | None = None,
        trace_parent_span: Any | None = None,
    ) -> dict[str, Any]:
        """Resume an interrupted Deep Agents run using LangGraph Command."""
        tid = thread_id or self._thread_id or "default"
        config = self._invocation_config(tid)

        resume_decision: dict[str, Any] = {"type": decision}
        if decision == "edit":
            resume_decision["edited_action"] = {"name": tool_name, "args": args or {}}
        elif decision == "reject" and args and isinstance(args.get("message"), str):
            resume_decision["message"] = args["message"]
        elif decision != "approve":
            raise ValueError(f"Unsupported resume decision: {decision}")

        with agent_run_trace_context(trace_parent_span or self._trace_parent_span):
            return cast(
                dict[str, Any],
                await self._agent.ainvoke(
                    Command(resume={"decisions": [resume_decision]}),
                    config=config,
                    context=self._context,
                ),
            )

    async def astream_resume_events(
        self,
        decision: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        thread_id: str | None = None,
        trace_parent_span: Any | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Stream events while resuming an interrupted Deep Agents run."""
        tid = thread_id or self._thread_id or "default"

        resume_decision: dict[str, Any] = {"type": decision}
        if decision == "edit":
            resume_decision["edited_action"] = {"name": tool_name, "args": args or {}}
        elif decision == "reject" and args and isinstance(args.get("message"), str):
            resume_decision["message"] = args["message"]
        elif decision != "approve":
            raise ValueError(f"Unsupported resume decision: {decision}")

        yield _hitl_decision_event(
            context=self._context,
            thread_id=tid,
            decision=decision,
            tool_name=tool_name,
            args=args,
        )

        async for event in self.astream_events(
            Command(resume={"decisions": [resume_decision]}),
            thread_id=tid,
            trace_parent_span=trace_parent_span,
        ):
            yield event

    async def astream_events(
        self,
        input_data: str | dict[str, Any] | Command,
        thread_id: str | None = None,
        trace_parent_span: Any | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Stream agent execution events using the LangGraph v2 astream format.

        Uses ``stream_mode=["messages", "updates", "custom"]`` with
        ``subgraphs=True`` and ``version="v2"`` so that:

        * Token streaming comes from the structured ``messages`` chunks rather
          than raw ``on_chat_model_stream`` callbacks — avoids the brittle
          string-matching that the old ``astream_events`` approach required.
        * Tool call IDs are real IDs taken from ``tool_call_chunks[*].id`` and
          from the ``ToolMessage.tool_call_id`` field, so ``ToolCallEvent`` and
          ``ToolResultEvent`` can be correlated by the client.
        * Subagent execution is visible via ``chunk["ns"]`` — events that
          arrive with a non-empty namespace came from a subagent and are
          translated to ``DelegationEvent``.
        * Custom status events emitted by tools / middleware via
          ``get_stream_writer()`` arrive as ``custom`` chunks.

        Args:
            input_data: User input (string or structured dict with ``messages``
                key)
            thread_id: Optional thread ID for state persistence

        Yields:
            AgentEvent: TokenEvent, ToolCallEvent, ToolResultEvent,
                       DelegationEvent, StatusEvent, DoneEvent, or ErrorEvent
        """
        tid = thread_id or self._thread_id or "default"

        if tid == "default" and not thread_id and not self._thread_id:
            logger.warning(
                "No thread_id set on astream_events — all operations share the 'default' "
                "thread which may cause cross-session state bleed in multi-user deployments"
            )

        if tid in self._aborted:
            self._aborted.discard(tid)
            yield ErrorEvent(message="Execution was aborted", code="ABORTED")
            return

        try:
            # Prepare input
            agent_input: Any
            if isinstance(input_data, Command):
                agent_input = input_data
            elif isinstance(input_data, str):
                from langchain_core.messages import HumanMessage

                messages = [HumanMessage(content=input_data)]
                agent_input = {"messages": messages}
            else:
                agent_input = input_data

            config = self._invocation_config(tid)

            # Accumulator for streaming tool call chunks.
            # Maps tool_call_id -> {"name": str, "args": str} so we can emit
            # ToolCallEvent once the name is first seen and assemble args.
            _pending_tool_calls: dict[str, dict[str, Any]] = {}
            _text_message_ids: set[str] = set()

            # Track active subagent delegations so we emit DelegationEvent once
            # per subagent invocation (on first subagent activity), not on every
            # chunk.
            _active_delegations: set[str] = set()
            previous_todos: list[dict[str, Any]] = []
            emitted_initial_plan = False
            pending_interrupt: InterruptEvent | None = None

            async def graph_chunks() -> AsyncIterator[dict[str, Any]]:
                with agent_run_trace_context(
                    trace_parent_span or self._trace_parent_span
                ):
                    source = self._agent.astream(
                        agent_input,
                        config=config,
                        context=self._context,
                        stream_mode=["messages", "updates", "custom"],
                        subgraphs=True,
                        version="v2",
                    )
                    try:
                        while True:
                            pending = asyncio.create_task(anext(source))
                            self._pending_steps[tid] = pending
                            try:
                                graph_chunk = await pending
                            except StopAsyncIteration:
                                return
                            except GraphInterrupt:
                                if pending_interrupt is None:
                                    raise
                                return
                            except asyncio.CancelledError:
                                if tid not in self._aborted:
                                    raise
                                # Wake the outer adapter so it emits ABORTED.
                                yield {}
                                return
                            finally:
                                if self._pending_steps.get(tid) is pending:
                                    self._pending_steps.pop(tid, None)
                            yield cast(dict[str, Any], graph_chunk)
                    finally:
                        await source.aclose()

            async for chunk in graph_chunks():
                # Check if aborted mid-stream
                if tid in self._aborted:
                    self._aborted.discard(tid)
                    yield ErrorEvent(message="Execution was aborted", code="ABORTED")
                    return

                if pending_interrupt is not None:
                    continue

                chunk_type: str = chunk.get("type", "")
                ns: tuple[str, ...] = chunk.get("ns", ())
                data: Any = chunk.get("data")

                # ── messages mode ────────────────────────────────────────────
                # Yields (message_chunk, metadata) tuples.
                # message_chunk is a LangChain BaseMessage subclass:
                #   AIMessageChunk  → token content or tool call fragments
                #   ToolMessage     → tool execution result
                if chunk_type == "messages":
                    msg, _metadata = data

                    if isinstance(msg, AIMessageChunk):
                        provider_name, model_name = _model_usage_identity(msg, _metadata)
                        yield ModelUsageEvent(
                            call_id=_model_usage_call_id(msg, _metadata, ns),
                            provider=provider_name,
                            model=model_name,
                            usage_metadata=_message_usage_metadata(msg),
                        )

                    # ── Token streaming ──────────────────────────────────────
                    # AIMessageChunk with text content → TokenEvent
                    if isinstance(msg, AIMessage) and msg.content:
                        text = _content_to_str(msg.content)
                        if text:
                            if msg.id:
                                _text_message_ids.add(msg.id)
                            yield TokenEvent(content=text)

                    # ── Tool call start ──────────────────────────────────────
                    # AIMessageChunk with tool_call_chunks carries real IDs.
                    # Chunks stream in over multiple messages; we emit
                    # ToolCallEvent on the first chunk that has a name.
                    if isinstance(msg, AIMessageChunk) and getattr(msg, "tool_call_chunks", None):
                        for tc_chunk in msg.tool_call_chunks:
                            tc_id: str | None = tc_chunk.get("id")
                            tc_name: str | None = tc_chunk.get("name")
                            tc_args: str = tc_chunk.get("args") or ""

                            if not tc_id:
                                continue

                            if tc_id not in _pending_tool_calls:
                                _pending_tool_calls[tc_id] = {"name": "", "args": ""}

                            # Name arrives on the first chunk for this tool call
                            if tc_name and not _pending_tool_calls[tc_id]["name"]:
                                _pending_tool_calls[tc_id]["name"] = tc_name
                                yield ToolCallEvent(
                                    name=tc_name,
                                    args={},  # args stream in; full args on result
                                    tool_call_id=tc_id,
                                )

                            _pending_tool_calls[tc_id]["args"] += tc_args

                    # ── Tool result ──────────────────────────────────────────
                    # ToolMessage carries the real tool_call_id that correlates
                    # to the ToolCallEvent emitted above.
                    if isinstance(msg, ToolMessage):
                        from server.app.storage.published_file import (
                            REFERENCE_PREFIX,
                            PublishedFile,
                        )

                        attachment = msg.artifact
                        if isinstance(attachment, dict) and isinstance(attachment.get("published_file"), PublishedFile):
                            published = attachment["published_file"]
                            yield ArtifactEvent(
                                artifact_id=published.id, name=published.filename,
                                kind=published.kind,
                                value=attachment["inline_body"] if published.kind == "raw" else REFERENCE_PREFIX + published.id,
                                media_type=published.media_type, filename=published.filename,
                            )
                        tool_call_id: str = getattr(msg, "tool_call_id", "") or ""
                        output = _content_to_str(msg.content) if msg.content else ""
                        _pending_tool_calls.pop(tool_call_id, None)
                        yield ToolResultEvent(
                            tool_call_id=tool_call_id,
                            output=output,
                            exit_code=0,
                        )

                # ── updates mode ─────────────────────────────────────────────
                # Yields {node_name: state_updates} dicts.
                # Used to detect subagent lifecycle events via namespace.
                elif chunk_type == "updates":
                    # Only root graph results are public deliverables. Subagent
                    # structured state is intermediate input to the parent.
                    if not ns and isinstance(data, Mapping):
                        for update in data.values():
                            if not isinstance(update, Mapping):
                                continue
                            for message in update.get("messages", []):
                                if isinstance(message, AIMessage) and message.id not in _text_message_ids:
                                    text = _content_to_str(message.content)
                                    if text:
                                        if message.id:
                                            _text_message_ids.add(message.id)
                                        yield TokenEvent(content=text)
                            result = update.get("structured_response")
                            if result is not None and not self._structured_response_as_artifact:
                                yield StructuredResponseEvent(value=result)
                            elif result is not None:
                                value = (
                                    result.model_dump(mode="json")
                                    if isinstance(result, BaseModel)
                                    else result
                                )
                                yield ArtifactEvent(
                                    artifact_id=str(uuid4()),
                                    name="structured-response",
                                    kind="data",
                                    value=value,
                                    media_type="application/json",
                                )
                    interrupt_requests = _extract_interrupt_requests_from_update(data)
                    if interrupt_requests:
                        first_request = interrupt_requests[0]
                        action_name = first_request.get("name")
                        tool_call_id_raw = first_request.get("id")
                        action_args = first_request.get("args")
                        tool_call_id_str = (
                            str(tool_call_id_raw) if tool_call_id_raw is not None else ""
                        )
                        interrupt_kind = str(first_request.get("kind", "input_required"))
                        pending_interrupt = InterruptEvent(
                            tool_call_id=tool_call_id_str,
                            tool_name=str(action_name) if action_name is not None else "unknown",
                            args=dict(action_args) if isinstance(action_args, Mapping) else {},
                            action_requests=interrupt_requests,
                            kind=interrupt_kind,
                        )
                        continue

                    todos = _extract_todos_from_update(data)
                    if todos is not None:
                        if todos and not emitted_initial_plan:
                            emitted_initial_plan = True
                            yield PlanningEvent(todos=todos)
                        for step_event in _completed_step_events(previous_todos, todos):
                            yield step_event
                        previous_todos = todos

                    summarization_event = _extract_summarization_event_from_update(data)
                    if summarization_event is not None:
                        file_path = summarization_event.get("file_path")
                        cutoff_index = summarization_event.get("cutoff_index")
                        yield ContextEvent(
                            action="summarized",
                            run_id=tid,
                            summarized_messages=int(cutoff_index)
                            if isinstance(cutoff_index, int)
                            else None,
                            summary_id=str(file_path) if file_path is not None else None,
                        )

                    is_subagent = any(s.startswith("tools:") for s in ns)

                    if is_subagent:
                        # Extract the pregel task ID from the namespace to use
                        # as a stable delegation identifier.
                        delegation_key = next((s for s in ns if s.startswith("tools:")), "")
                        if delegation_key and delegation_key not in _active_delegations:
                            _active_delegations.add(delegation_key)
                            # Extract tool_call_id portion (after "tools:")
                            subagent_id = (
                                delegation_key.split(":", 1)[1]
                                if ":" in delegation_key
                                else delegation_key
                            )
                            yield DelegationEvent(
                                from_agent="main",
                                to_agent="subagent",
                                task=subagent_id,
                            )

                # ── custom mode ───────────────────────────────────────────────
                # Yields arbitrary dicts emitted via get_stream_writer() in
                # tools or middleware — e.g. {"status": "thinking"}.
                elif chunk_type == "custom":
                    if isinstance(data, dict):
                        event_name = data.get("event") or data.get("type")
                        if event_name == "tool_context_injected":
                            yield ToolSafetyEvent(
                                action="context_injected",
                                tool_name=str(data.get("tool_name", "unknown")),
                                tool_call_id=(
                                    str(data["tool_call_id"])
                                    if data.get("tool_call_id") is not None
                                    else None
                                ),
                                fields=[
                                    str(field)
                                    for field in data.get("fields", [])
                                    if field is not None
                                ],
                                overwritten_fields=[
                                    str(field)
                                    for field in data.get("overwritten_fields", [])
                                    if field is not None
                                ],
                                session_id=(
                                    str(data["session_id"])
                                    if data.get("session_id") is not None
                                    else None
                                ),
                                run_id=(
                                    str(data["run_id"]) if data.get("run_id") is not None else None
                                ),
                                scope_keys=[
                                    str(key)
                                    for key in data.get("scope_keys", [])
                                    if key is not None
                                ],
                            )
                        elif event_name == "tool_argument_validation_failed":
                            raw_errors = data.get("errors", [])
                            errors = [
                                dict(error) for error in raw_errors if isinstance(error, Mapping)
                            ]
                            yield ToolSafetyEvent(
                                action="argument_validation_failed",
                                tool_name=str(data.get("tool_name", "unknown")),
                                tool_call_id=(
                                    str(data["tool_call_id"])
                                    if data.get("tool_call_id") is not None
                                    else None
                                ),
                                errors=errors,
                                message="Tool argument validation failed",
                                session_id=(
                                    str(data["session_id"])
                                    if data.get("session_id") is not None
                                    else None
                                ),
                                run_id=(
                                    str(data["run_id"]) if data.get("run_id") is not None else None
                                ),
                                scope_keys=[
                                    str(key)
                                    for key in data.get("scope_keys", [])
                                    if key is not None
                                ],
                            )
                        elif event_name == "tool_blocked":
                            yield ToolSafetyEvent(
                                action="blocked",
                                tool_name=str(data.get("tool_name", "unknown")),
                                tool_call_id=(
                                    str(data["tool_call_id"])
                                    if data.get("tool_call_id") is not None
                                    else None
                                ),
                                message=str(data.get("message", "Tool blocked")),
                                session_id=(
                                    str(data["session_id"])
                                    if data.get("session_id") is not None
                                    else None
                                ),
                                run_id=(
                                    str(data["run_id"]) if data.get("run_id") is not None else None
                                ),
                                scope_keys=[
                                    str(key)
                                    for key in data.get("scope_keys", [])
                                    if key is not None
                                ],
                            )

                        status = data.get("status")
                        if status and isinstance(status, str):
                            yield StatusEvent(status=status)

            # A consumer can resume as soon as it sees the interrupt. Exhausting the
            # graph stream first lets LangGraph finish writing its checkpoint.
            if pending_interrupt is not None:
                yield pending_interrupt
                yield StatusEvent(
                    status="waiting_for_auth"
                    if pending_interrupt.kind == "auth_required"
                    else "waiting_for_approval"
                )
                return
            yield DoneEvent()

        except GraphInterrupt as interrupt_exc:
            peer_requests = _extract_interrupt_requests_from_update({
                "__interrupt__": getattr(interrupt_exc, "interrupts", ()),
            })
            if peer_requests and peer_requests[0].get("kind") in PEER_INTERRUPTS:
                first = peer_requests[0]
                yield InterruptEvent(
                    tool_call_id=str(first["id"]), tool_name=first["name"],
                    args=first["args"], action_requests=peer_requests, kind=first["kind"],
                )
                return
            interrupt_requests = _extract_interrupt_requests(interrupt_exc)
            if interrupt_requests:
                first_request = interrupt_requests[0]
                tool_call = first_request.get("action", {})
                tool_args = tool_call.get("args", {}) if isinstance(tool_call, Mapping) else {}
                yield InterruptEvent(
                    tool_call_id=str(tool_call.get("id", ""))
                    if isinstance(tool_call, Mapping)
                    else "",
                    tool_name=str(tool_call.get("name", ""))
                    if isinstance(tool_call, Mapping)
                    else "",
                    args=dict(tool_args) if isinstance(tool_args, Mapping) else {},
                    action_requests=interrupt_requests,
                )
                yield StatusEvent(status="waiting_for_approval")
                return
            yield ErrorEvent(
                message="Interrupted without action request metadata", code="INTERRUPT_ERROR"
            )

        except Exception as e:
            logger.error("DeepAgentRuntime stream failed", error=str(e), exc_info=True)
            yield ErrorEvent(message=str(e), code="RUNTIME_ERROR")

    async def ainvoke(
        self,
        input_data: str | dict[str, Any],
        thread_id: str | None = None,
        trace_parent_span: Any | None = None,
    ) -> dict[str, Any]:
        """Execute agent and return final result.

        Args:
            input_data: User input (string or structured dict)
            thread_id: Optional thread ID for state persistence

        Returns:
            Final agent state with messages and output
        """
        tid = thread_id or self._thread_id or "default"

        if tid in self._aborted:
            self._aborted.discard(tid)
            return {
                "error": "Execution was aborted",
                "code": "ABORTED",
                "messages": [],
            }

        try:
            # Prepare input
            if isinstance(input_data, str):
                from langchain_core.messages import HumanMessage

                messages = [HumanMessage(content=input_data)]
                agent_input = {"messages": messages}
            else:
                agent_input = input_data

            config = self._invocation_config(tid)

            # Invoke the agent
            with agent_run_trace_context(
                trace_parent_span or self._trace_parent_span
            ):
                result = await self._agent.ainvoke(
                    agent_input,
                    config=config,
                    context=self._context,
                )

            return {
                "output": result,
                "messages": result.get("messages", []),
                "thread_id": tid,
            }

        except Exception as e:
            return {
                "error": str(e),
                "code": "INVOKE_ERROR",
                "messages": [],
            }

    async def get_state(self, thread_id: str | None = None) -> dict[str, Any] | None:
        """Get current agent state.

        Args:
            thread_id: Optional thread ID to get state for

        Returns:
            Current state dict or None
        """
        tid = thread_id or self._thread_id or "default"

        try:
            config = {"configurable": {"thread_id": tid}}
            with operation("cognition.checkpoint.inspect"):
                state = await self._agent.aget_state(config)

            if state:
                return {
                    "values": state.values if hasattr(state, "values") else {},
                    "next": state.next if hasattr(state, "next") else [],
                    "tasks": state.tasks if hasattr(state, "tasks") else [],
                    "thread_id": tid,
                }
            return None

        except Exception:
            logger.warning(
                "Failed to retrieve agent state — returning None",
                thread_id=tid,
                exc_info=True,
            )
            return None

    async def abort(self, thread_id: str | None = None) -> bool:
        """Cancel current execution.

        Args:
            thread_id: Optional thread ID to abort

        Returns:
            True if abort was signaled
        """
        tid = thread_id or self._thread_id or "default"
        self._aborted.add(tid)
        pending = self._pending_steps.get(tid)
        if pending is not None:
            pending.cancel()
        return True

    async def get_checkpointer(self) -> BaseCheckpointSaver:
        """Get checkpoint saver for state persistence.

        Returns:
            Configured checkpoint saver instance
        """
        return self._checkpointer


def _resolve_middleware(mw_spec: str | dict[str, Any]) -> Any:
    """Construct one of the declarative middleware types admitted by the runtime."""
    from langchain.agents.middleware import (
        HumanInTheLoopMiddleware,
        PIIMiddleware,
        ToolCallLimitMiddleware,
        ToolRetryMiddleware,
    )

    from server.app.declarative import middleware_options

    name, options = middleware_options(mw_spec)
    factories: dict[str, Any] = {
        "tool_retry": ToolRetryMiddleware,
        "tool_call_limit": ToolCallLimitMiddleware,
        "pii": PIIMiddleware,
        "human_in_the_loop": HumanInTheLoopMiddleware,
    }
    return factories[name](**options)


async def create_agent_runtime(
    definition: AgentDefinition,
    workspace_path: str | Path,
    thread_id: str | None = None,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    config_store: ConfigStore | None = None,
    artifact_store: ArtifactStore | None = None,
    scope: dict[str, str] | None = None,
    model: BaseChatModel | None = None,
) -> DeepAgentRuntime:
    """Create an AgentRuntime from an AgentDefinition.

    Factory function that creates a DeepAgentRuntime instance from a
    declarative agent definition.

    Args:
        definition: AgentDefinition with tools, MCP, and runtime configuration.
        workspace_path: Path to the project workspace
        thread_id: Optional thread ID for state persistence
        settings: Optional settings override
        checkpointer: Optional pre-configured checkpointer

    Returns:
        Configured DeepAgentRuntime instance

    Example:
        >>> definition = load_agent_definition(".cognition/agent.yaml")
        >>> runtime = create_agent_runtime(
        ...     definition=definition,
        ...     workspace_path="/path/to/project",
        ...     thread_id="session-123",
        ... )
        >>> async for event in runtime.astream_events("Analyze this code"):
        ...     print(event)
    """
    settings = settings or get_settings()
    workspace_path = Path(workspace_path).resolve()

    from server.app.agent.capability_policy import admit_definition
    from server.app.agent.mcp_client import McpServerConfig
    from server.app.agent.resolver import RuntimeResolver
    from server.app.storage.common import canonical_json_digest
    from server.app.storage.scoped_state import SessionCheckpointer

    effective_scope = dict(scope or {})
    await admit_definition(definition, effective_scope, config_store, settings)
    if model is None:
        resolver = RuntimeResolver(config_store, settings)
        resolved = await resolver.resolve_runtime_model_for_session(None, effective_scope, definition)
        model = resolved.model
    logical_thread = thread_id or str(uuid4())
    owner = ("embedded-" + canonical_json_digest({"scope": effective_scope, "thread": logical_thread})
             if effective_scope else logical_thread)
    async with AsyncExitStack() as resources:
        if checkpointer is None:
            storage = create_storage_backend(settings)
            resources.push_async_callback(storage.close)
            await storage.initialize()
            checkpointer = await storage.get_checkpointer()
        saver = SessionCheckpointer(checkpointer, owner)
        config = definition.config
        result = await create_cognition_agent(CognitionAgentParams(
            config_store=config_store, artifact_store=artifact_store, scope=effective_scope,
            project_path=workspace_path, model=model, system_prompt=definition.system_prompt,
            publication_policy=definition.publication, memory=definition.memory,
            subagents=definition.subagents, async_subagents=definition.async_subagents,
            middleware=[_resolve_middleware(spec) for spec in definition.middleware],
            permissions=definition.permissions, response_format=definition.response_format,
            interrupt_on={name: policy.model_dump(exclude_none=True) for name, policy in definition.interrupt_on.items()},
            blocked_tools=config.blocked_tools, excluded_tools=config.excluded_tools,
            sandbox_profile=config.sandbox_profile, sandbox_execution_role_arn=config.sandbox_execution_role_arn,
            tool_token_limit_before_evict=config.tool_token_limit_before_evict, context_policy=config.context_policy,
            mcp_configs=[McpServerConfig.from_agent_config(alias, server, settings, agent_name=definition.name,
                agent_revision=1, effective_scope=effective_scope) for alias, server in definition.mcp.servers.items()],
            checkpointer=saver, settings=settings,
        ))
        if terminate := getattr(result.sandbox_backend, "terminate", None):
            resources.push_async_callback(asyncio.to_thread, terminate)
        runtime = DeepAgentRuntime(agent=result.agent, checkpointer=saver, thread_id=owner,
            recursion_limit=config.recursion_limit or 1000,
            context=CognitionContext.from_scope(effective_scope, session_id=logical_thread, thread_id=owner,
                agent_name=definition.name, sandbox_backend=result.sandbox_backend))
        runtime._owned_resources = resources.pop_all()
        return runtime


# Type alias for runtime implementations
AgentRuntimeType = DeepAgentRuntime

__all__ = [
    "AgentRuntime",
    "DeepAgentRuntime",
    "create_agent_runtime",
    "AgentEvent",
    "TokenEvent",
    "ToolCallEvent",
    "ToolResultEvent",
    "ToolSafetyEvent",
    "StatusEvent",
    "DoneEvent",
    "ErrorEvent",
    "StepCompleteEvent",
    "PlanningEvent",
    "InterruptEvent",
    "HitlDecisionEvent",
    "UsageEvent",
    "ModelUsageEvent",
    "AgentRuntimeType",
]
