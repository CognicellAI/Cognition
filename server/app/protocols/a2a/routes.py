"""A2A route mounting for Cognition's FastAPI application.

Uses catch-all dynamic dispatch so agents created at runtime are
immediately available via A2A without a server restart. Both the
card discovery and JSON-RPC endpoints resolve agents at request time
using scope-aware ConfigRegistry lookups.

Endpoints:
  GET  /.well-known/agent-card.json?assistant_id={name}  ->  agent card
  GET  /.well-known/agent-card.json                      ->  primary agent card
  GET  /a2a/{agent_name}/.well-known/agent-card.json      ->  agent card
  POST /a2a/{agent_name}                                 ->  JSON-RPC A2A methods
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import TYPE_CHECKING, Any

import structlog
from a2a.helpers.proto_helpers import (
    new_data_artifact_update_event,
    new_raw_artifact_update_event,
    new_text_artifact_update_event,
    new_url_artifact_update_event,
)
from a2a.server.agent_execution import RequestContext, SimpleRequestContextBuilder
from a2a.server.context import ServerCallContext
from a2a.server.events import Event
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.request_handlers.request_handler import validate_request_params
from a2a.server.routes.jsonrpc_dispatcher import (
    DefaultServerCallContextBuilder,
    JsonRpcDispatcher,
    build_error_response,
)
from a2a.types import (
    CancelTaskRequest,
    SendMessageRequest,
    SubscribeToTaskRequest,
    Task,
    TaskState,
)
from a2a.utils.errors import (
    ContentTypeNotSupportedError,
    InvalidParamsError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
    VersionNotSupportedError,
)
from fastapi import FastAPI
from google.protobuf.json_format import (  # type: ignore[import-untyped]
    MessageToDict,
    ParseDict,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from server.app.agent.task_runtime import (
    AgentTaskRuntime,
    CancelTask,
    GetTask,
    SubscribeTask,
)
from server.app.exceptions import (
    RateLimitError,
    RuntimeTaskNotCancelableError,
    RuntimeTaskNotFoundError,
)
from server.app.models import TaskStatus
from server.app.observability import (
    A2A_ACTIVE_SUBSCRIBERS,
    A2A_REQUESTS_TOTAL,
    A2A_SUBSCRIPTIONS_TOTAL,
)
from server.app.protocols.a2a.card import build_agent_card_for_agent
from server.app.protocols.a2a.executor import CognitionA2AExecutor
from server.app.protocols.a2a.idempotency import request_fingerprint
from server.app.protocols.a2a.retention import A2ARetentionManager
from server.app.protocols.a2a.security import A2ACardSecurity, parse_a2a_card_security
from server.app.protocols.a2a.task_store import (
    CognitionTaskStore,
    effective_scope_from_context,
)
from server.app.rate_limiter import RateLimitConfig, RateLimiter, budget_key

CURRENT_A2A_VERSION = "1.0"
_SUPPORTED_VERSION = re.compile(rf"{re.escape(CURRENT_A2A_VERSION)}(?:\.[0-9]+)?")

if TYPE_CHECKING:
    from server.app.llm.deep_agent_service import SessionAgentManager
    from server.app.settings import Settings
    from server.app.storage.artifact_store import ArtifactStore
    from server.app.storage.backend import StorageBackend
    from server.app.storage.config_store import ConfigStore

logger = structlog.get_logger(__name__)


def _extract_scope(
    headers: dict[str, str],
    scope_keys: list[str],
) -> dict[str, str] | None:
    """Extract scope from X-Cognition-Scope-* headers."""
    if not scope_keys:
        return None
    scope: dict[str, str] = {}
    for key in scope_keys:
        header_name = f"x-cognition-scope-{key.replace('_', '-')}"
        val = headers.get(header_name)
        if val:
            scope[key] = val
    return scope or None


def _request_base_url(request: Request) -> str:
    """Return the externally visible request base URL without a trailing slash."""
    return str(request.base_url).rstrip("/")


def _missing_scope_response(
    request: Request,
    scope_keys: list[str],
    *,
    scoping_enabled: bool,
) -> JSONResponse | None:
    """Reject partial trusted scope before resolving an agent or runtime task."""
    if not scoping_enabled:
        return None
    scope = _extract_scope(dict(request.headers), scope_keys) or {}
    missing = [key for key in scope_keys if key not in scope]
    if not missing:
        return None
    return JSONResponse(
        {
            "error": "Missing required Cognition scope headers",
            "code": "PERMISSION_DENIED",
            "details": {"missing_scope_keys": missing},
        },
        status_code=403,
    )


class _ScopedCallContextBuilder(DefaultServerCallContextBuilder):
    """Attach Cognition's trusted effective scope to every SDK call context."""

    def __init__(self, scope_keys: list[str]) -> None:
        self._scope_keys = scope_keys

    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        context.state["effective_scope"] = (
            _extract_scope(dict(request.headers), self._scope_keys) or {}
        )
        extensions, alias_used = _requested_extensions_from_headers(request.headers)
        context.state["a2a_requested_extensions"] = extensions
        context.state["a2a_extension_alias_used"] = alias_used
        return context


class _IdempotentRequestContextBuilder(SimpleRequestContextBuilder):
    """Generate stable server IDs from the A2A message idempotency key."""

    def __init__(
        self,
        task_store: CognitionTaskStore,
        agent_name: str,
        *,
        message_id_idempotency: bool,
    ) -> None:
        super().__init__(task_store=task_store)
        self._cognition_task_store = task_store
        self._agent_name = agent_name
        self._message_id_idempotency = message_id_idempotency

    def task_id_for(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> str | None:
        """Return the stable task ID for a new idempotent message."""
        if params.message.task_id:
            return str(params.message.task_id)
        if not self._message_id_idempotency:
            return None
        if not params.message.message_id:
            return None
        scope_key = json.dumps(
            effective_scope_from_context(context),
            sort_keys=True,
            separators=(",", ":"),
        )
        return str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"cognition:a2a:{self._agent_name}:{scope_key}:{params.message.message_id}",
            )
        )

    async def build(
        self,
        context: ServerCallContext,
        params: SendMessageRequest | None = None,
        task_id: str | None = None,
        context_id: str | None = None,
        task: Task | None = None,
    ) -> RequestContext:
        """Resolve repeat submissions to their original task and context IDs."""
        if params is not None and task_id is None:
            task_id = self.task_id_for(params, context)
        if task_id is not None and context_id is None:
            existing = await self._cognition_task_store.get(task_id, context)
            if existing is not None:
                context_id = existing.context_id
            else:
                context_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"cognition:a2a-context:{task_id}"))
        return await super().build(
            context=context,
            params=params,
            task_id=task_id,
            context_id=context_id,
            task=task,
        )


class _ScopedRequestHandler(DefaultRequestHandler):
    """Use durable runtime operations for cancellation and resubscription."""

    def __init__(
        self,
        *,
        runtime: AgentTaskRuntime,
        cognition_task_store: CognitionTaskStore,
        agent_name: str,
        session_agent_manager: SessionAgentManager,
        request_context_builder: _IdempotentRequestContextBuilder,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            task_store=cognition_task_store,
            request_context_builder=request_context_builder,
            **kwargs,
        )
        self._runtime = runtime
        self._cognition_task_store = cognition_task_store
        self._agent_name = agent_name
        self._agent_manager = session_agent_manager
        self._idempotent_context_builder = request_context_builder

    @validate_request_params
    async def on_message_send(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> Any:
        await self._bind_request_fingerprint(params, context)
        existing = await self._idempotent_task_response(params, context)
        return existing if existing is not None else await super().on_message_send(params, context)

    @validate_request_params
    async def on_message_send_stream(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> AsyncGenerator[Event, None]:
        await self._bind_request_fingerprint(params, context)
        existing = await self._idempotent_task_response(params, context)
        if existing is not None:
            yield existing
            return
        async for event in super().on_message_send_stream(params, context):
            yield event

    @validate_request_params
    async def on_cancel_task(
        self,
        params: CancelTaskRequest,
        context: ServerCallContext,
    ) -> Any:
        scope = effective_scope_from_context(context)
        try:
            task = await self._runtime.cancel(
                CancelTask(params.id, self._agent_name, scope),
            )
        except RuntimeTaskNotFoundError as exc:
            raise TaskNotFoundError from exc
        except RuntimeTaskNotCancelableError as exc:
            raise TaskNotCancelableError from exc
        return await self._cognition_task_store.project(task)

    @validate_request_params
    async def on_subscribe_to_task(
        self,
        params: SubscribeToTaskRequest,
        context: ServerCallContext,
    ) -> AsyncGenerator[Event, None]:
        scope = effective_scope_from_context(context)
        current = await self._cognition_task_store.get(params.id, context)
        if current is None:
            raise TaskNotFoundError
        if _is_terminal_task(current):
            raise UnsupportedOperationError
        yield current

        signature = _task_signature(current)
        terminal_projection: Task | None = None
        A2A_ACTIVE_SUBSCRIBERS.inc()
        A2A_SUBSCRIPTIONS_TOTAL.labels(outcome="started").inc()
        try:
            async for runtime_event in self._runtime.subscribe(
                SubscribeTask(params.id, self._agent_name, scope)
            ):
                artifact_update = _artifact_update_from_runtime_event(
                    current.id,
                    current.context_id,
                    await self._cognition_task_store.resolve_part(runtime_event.payload, scope),
                ) if runtime_event.event_type == "artifact.updated" else None
                if artifact_update is not None:
                    yield artifact_update
                    continue
                projected = await self._cognition_task_store.get(params.id, context)
                if projected is None:
                    raise TaskNotFoundError
                new_signature = _task_signature(projected)
                if _is_terminal_task(projected):
                    # Durable events are replayed in causal order, but task
                    # projection reads can observe the terminal state while
                    # replaying an earlier event. Defer it so an artifact
                    # update can never become the stream's final event.
                    terminal_projection = projected
                    signature = new_signature
                    continue
                if new_signature != signature:
                    signature = new_signature
                    yield projected
        except RuntimeTaskNotFoundError as exc:
            raise TaskNotFoundError from exc
        finally:
            A2A_ACTIVE_SUBSCRIBERS.dec()
            A2A_SUBSCRIPTIONS_TOTAL.labels(outcome="ended").inc()

        if terminal_projection is None:
            terminal_projection = await self._cognition_task_store.get(params.id, context)
        if terminal_projection is not None and _is_terminal_task(terminal_projection):
            yield terminal_projection

    async def _idempotent_task_response(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> Task | None:
        task_id = self._idempotent_context_builder.task_id_for(params, context)
        if task_id is None:
            return None
        task = await self._runtime.get(
            GetTask(
                task_id,
                self._agent_name,
                effective_scope_from_context(context),
            )
        )
        if task is None:
            return None
        if params.message.task_id:
            if TaskStatus.is_terminal(task.status):
                raise UnsupportedOperationError
            # A distinct message naming an input-required task is a
            # continuation, not a duplicate submission.
            return None
        fingerprint = context.state.get("a2a_request_fingerprint")
        stored_fingerprint = task.metadata.get("a2a_request_fingerprint")
        if stored_fingerprint is not None and fingerprint != stored_fingerprint:
            from server.app.observability import A2A_IDEMPOTENCY_TOTAL

            A2A_IDEMPOTENCY_TOTAL.labels(outcome="conflict").inc()
            raise InvalidParamsError(
                message="A2A message_id was already used for a different request"
            )
        from server.app.observability import A2A_IDEMPOTENCY_TOTAL

        A2A_IDEMPOTENCY_TOTAL.labels(outcome="reused").inc()
        if task.metadata.get("interaction_mode") == "message":
            return await self._cognition_task_store.project_message(task)
        return await self._cognition_task_store.project(task)

    async def _bind_request_fingerprint(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> None:
        """Attach the canonical fingerprint before idempotency short-circuiting."""
        task_id = self._idempotent_context_builder.task_id_for(params, context)
        if task_id is None:
            return
        existing = await self._cognition_task_store.get(task_id, context)
        context_id = (
            existing.context_id
            if existing is not None
            else str(uuid.uuid5(uuid.NAMESPACE_URL, f"cognition:a2a-context:{task_id}"))
        )
        context.state["a2a_request_fingerprint"] = request_fingerprint(
            params,
            agent_name=self._agent_name,
            effective_scope=effective_scope_from_context(context),
            task_id=task_id,
            context_id=context_id,
        )


def _is_terminal_task(task: Task) -> bool:
    return task.status.state in {
        TaskState.TASK_STATE_COMPLETED,
        TaskState.TASK_STATE_FAILED,
        TaskState.TASK_STATE_CANCELED,
        TaskState.TASK_STATE_REJECTED,
    }


def _task_signature(task: Task) -> bytes:
    """Return a deterministic projection signature for subscription changes."""
    return bytes(task.SerializeToString(deterministic=True))


def _artifact_update_from_runtime_event(
    task_id: str,
    context_id: str,
    payload: dict[str, Any],
) -> Event | None:
    """Rehydrate a persisted artifact update for reconnecting subscribers."""
    kind = payload.get("kind")
    name = str(payload.get("name") or "response")
    artifact_id = str(payload.get("artifact_id") or "response")
    media_type = payload.get("media_type")
    media_type = str(media_type) if media_type is not None else None
    append = bool(payload.get("append"))
    last_chunk = bool(payload.get("last_chunk"))
    if kind == "text":
        update = new_text_artifact_update_event(
            task_id=task_id,
            context_id=context_id,
            name=name,
            text=str(payload.get("value") or ""),
            artifact_id=artifact_id,
            append=append,
            last_chunk=last_chunk,
        )
        update.artifact.parts[0].metadata.update(payload.get("metadata") or {})
        if media_type:
            update.artifact.parts[0].media_type = media_type
        return update
    if kind == "data":
        return new_data_artifact_update_event(
            task_id=task_id,
            context_id=context_id,
            name=name,
            data=payload.get("value"),
            artifact_id=artifact_id,
            media_type=media_type,
            append=append,
            last_chunk=last_chunk,
        )
    if kind == "raw" and isinstance(payload.get("value"), str):
        import base64

        return new_raw_artifact_update_event(
            raw=base64.b64decode(payload["value"]),
            filename=payload.get("filename"),
            task_id=task_id,
            context_id=context_id,
            name=name,
            artifact_id=artifact_id,
            media_type=media_type,
            append=append,
            last_chunk=last_chunk,
        )
    if kind == "url":
        return new_url_artifact_update_event(
            url=str(payload.get("value") or ""),
            filename=payload.get("filename"),
            task_id=task_id,
            context_id=context_id,
            name=name,
            artifact_id=artifact_id,
            media_type=media_type,
            append=append,
            last_chunk=last_chunk,
        )
    return None


def _jsonrpc_error_response(
    request_id: str | int | None,
    code: int,
    message: str,
) -> JSONResponse:
    """Return a JSON-RPC error response with HTTP 200 transport semantics."""
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {
                "code": code,
                "message": message,
            },
        },
        status_code=200,
    )


def _response_headers(response: Response) -> dict[str, str]:
    """Copy response headers that remain valid after body transformation."""
    headers = dict(response.headers)
    headers.pop("content-length", None)
    headers.setdefault("a2a-version", CURRENT_A2A_VERSION)
    return headers


async def _request_for_sdk(request: Request, payload: dict[str, object]) -> Request:
    """Build a Starlette request without changing the public 1.0 wire shape."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    scope = dict(request.scope)
    raw_headers = [
        (key, value)
        for key, value in request.scope.get("headers", [])
        if key.lower() != b"content-length"
    ]
    raw_headers.append((b"content-length", str(len(body)).encode("ascii")))
    scope["headers"] = raw_headers

    sent = False

    async def receive() -> dict[str, object]:
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


def _discard_unknown_proto_fields(payload: dict[str, object]) -> dict[str, object]:
    """Canonicalize known A2A params while ignoring forward-compatible fields."""
    method = payload.get("method")
    params = payload.get("params")
    if not isinstance(method, str) or not isinstance(params, dict):
        return payload
    model_class = JsonRpcDispatcher.METHOD_TO_MODEL.get(method)
    if model_class is None:
        return payload
    try:
        parsed = ParseDict(
            params,
            model_class(),
            ignore_unknown_fields=True,
        )
    except Exception:
        # Preserve invalid recognized values for the SDK's normal structured
        # InvalidParamsError handling.
        return payload
    return {
        **payload,
        "params": MessageToDict(parsed, preserving_proto_field_name=False),
    }


async def mount_a2a_routes(
    app: FastAPI,
    settings: Settings,
    config_store: ConfigStore,
    session_agent_manager: SessionAgentManager,
    store: StorageBackend,
    version: str,
    artifact_store: ArtifactStore | None = None,
    message_id_idempotency: bool = True,
    card_security: A2ACardSecurity | None = None,
    rate_limiter: RateLimiter | None = None,
) -> None:
    """Mount A2A protocol routes on the FastAPI app.

    Registers two routes:
    1. Scope-aware card discovery at /.well-known/agent-card.json
    2. Catch-all JSON-RPC at /a2a/{agent_name}

    Both resolve agents at request time. No restart needed when agents
    are created or have ``a2a.exposed`` toggled.
    """
    limiter = rate_limiter or RateLimiter(RateLimitConfig(
        requests_per_minute=settings.rate_limit_per_minute,
        burst_size=settings.rate_limit_burst,
        max_buckets=settings.rate_limit_max_buckets,
    ), getattr(store, "debit_rate_budget", None))
    scope_keys = list(settings.scope_keys)
    scoping_enabled = bool(getattr(settings, "scoping_enabled", False))
    if card_security is None:
        card_security = parse_a2a_card_security(
            getattr(settings, "a2a_security_schemes", {}),
            getattr(settings, "a2a_security_requirements", []),
        )

    runtime = AgentTaskRuntime(
        store,
        default_workspace_path=str(settings.workspace_path),
        artifact_store=artifact_store,
        config_store=config_store,
    )
    handlers: dict[tuple[str, tuple[str, ...]], _ScopedRequestHandler] = {}
    retention = A2ARetentionManager(
        runtime,
        store,
        artifact_store,
        ttl_seconds=getattr(settings, "a2a_terminal_task_ttl_seconds", 0),
        interval_seconds=getattr(settings, "a2a_cleanup_interval_seconds", 3600.0),
        batch_size=getattr(settings, "a2a_cleanup_batch_size", 100),
        grace_seconds=getattr(settings, "a2a_cleanup_grace_seconds", 300),
    )
    cards_last_modified = format_datetime(datetime.now(UTC), usegmt=True)

    def effective_agent(agent: Any, scope: dict[str, str] | None) -> Any:
        if agent.a2a.outbound_peer is None or agent.permits_outbound_peer(
            scope or {},
            enabled=getattr(settings, "outbound_a2a_enabled", False),
            blocked=getattr(settings, "blocked_tools", None),
        ):
            return agent
        return agent.model_copy(update={
            "a2a": agent.a2a.model_copy(update={"outbound_peer": None})
        })

    def get_handler(agent: Any, card: Any) -> _ScopedRequestHandler:
        agent_name = str(agent.name)
        input_modes = tuple(card.default_input_modes)
        a2a_config_key = json.dumps(
            agent.a2a.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        handler_key = (agent_name, (*input_modes, a2a_config_key))
        handler = handlers.get(handler_key)
        if handler is None:
            task_store = CognitionTaskStore(
                runtime,
                store,
                agent_name=agent_name,
                artifact_store=artifact_store,
            )
            executor = CognitionA2AExecutor(
                runtime=runtime,
                task_store=task_store,
                session_agent_manager=session_agent_manager,
                agent_name=agent_name,
                a2a_config=agent.a2a,
                supported_input_modes=input_modes,
                message_id_idempotency=message_id_idempotency,
                max_raw_part_bytes=getattr(
                    settings,
                    "a2a_max_raw_part_bytes",
                    10 * 1024 * 1024,
                ),
                max_parts=getattr(settings, "a2a_max_parts", 64),
                max_message_bytes=getattr(settings, "a2a_max_message_bytes", 16 * 1024 * 1024),
                max_text_part_bytes=getattr(
                    settings, "a2a_max_text_part_bytes", 2 * 1024 * 1024
                ),
                max_data_part_bytes=getattr(
                    settings, "a2a_max_data_part_bytes", 2 * 1024 * 1024
                ),
                max_output_artifacts=getattr(settings, "a2a_max_output_artifacts", 100),
                max_output_bytes=getattr(
                    settings, "a2a_max_output_bytes", 16 * 1024 * 1024
                ),
                stream_chunk_bytes=getattr(settings, "a2a_stream_chunk_bytes", 4096),
                stream_flush_interval_seconds=getattr(
                    settings, "a2a_stream_flush_interval_seconds", 0.25
                ),
            )
            context_builder = _IdempotentRequestContextBuilder(
                task_store,
                agent_name,
                message_id_idempotency=message_id_idempotency,
            )
            handler = _ScopedRequestHandler(
                runtime=runtime,
                cognition_task_store=task_store,
                agent_name=agent_name,
                session_agent_manager=session_agent_manager,
                request_context_builder=context_builder,
                agent_executor=executor,
                agent_card=card,
            )
            handlers[handler_key] = handler
        return handler

    def card_response(card: Any) -> JSONResponse:
        """Serialize a schema-valid Agent Card with cache metadata."""
        payload = MessageToDict(card, preserving_proto_field_name=False)
        etag = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return JSONResponse(
            payload,
            headers={
                # Agent definitions are scope-visible and may differ between
                # host-authorized application scopes. Never permit a shared
                # intermediary to reuse one scope's card for another caller.
                "cache-control": "private, max-age=60",
                "etag": f'"{etag}"',
                "last-modified": cards_last_modified,
            },
        )

    # --- Scope-aware card discovery route ---
    async def agent_card_handler(request: Request) -> JSONResponse:
        """GET /.well-known/agent-card.json[?assistant_id={name}]."""
        scope_error = _missing_scope_response(
            request,
            scope_keys,
            scoping_enabled=scoping_enabled,
        )
        if scope_error is not None:
            return scope_error
        assistant_id = request.query_params.get("assistant_id")
        scope = _extract_scope(dict(request.headers), scope_keys)

        agents = await config_store.list_agent_definitions(scope=scope or None)
        a2a_agents = sorted(
            [a for a in agents if a.a2a.exposed and a.mode != "subagent" and not a.hidden],
            key=lambda agent: agent.name,
        )

        # A2A defines this well-known URI as one Agent Card, not a catalog.
        # `assistant_id` remains available for Cognition's multi-agent routing;
        # without it, use the deterministic first visible agent.
        agent = (
            next((a for a in a2a_agents if a.name == assistant_id), None)
            if assistant_id
            else (a2a_agents[0] if a2a_agents else None)
        )
        if not agent:
            return JSONResponse(
                {"error": "Agent not found"},
                status_code=404,
            )

        agent = effective_agent(agent, scope)
        card = build_agent_card_for_agent(
            agent,
            _request_base_url(request),
            version,
            security=card_security,
        )
        return card_response(card)

    async def per_agent_card_handler(request: Request) -> JSONResponse:
        """GET /a2a/{agent_name}/.well-known/agent-card.json."""
        scope_error = _missing_scope_response(
            request,
            scope_keys,
            scoping_enabled=scoping_enabled,
        )
        if scope_error is not None:
            return scope_error
        agent_name = request.path_params.get("agent_name", "")
        scope = _extract_scope(dict(request.headers), scope_keys)
        agent = await config_store.get_agent_definition(agent_name, scope=scope or None)
        if agent is None or not agent.a2a.exposed or agent.mode == "subagent" or agent.hidden:
            return JSONResponse(
                {"error": "Agent not found"},
                status_code=404,
            )

        agent = effective_agent(agent, scope)
        card = build_agent_card_for_agent(
            agent,
            _request_base_url(request),
            version,
            security=card_security,
        )
        return card_response(card)

    # --- Catch-all JSON-RPC endpoint ---
    async def a2a_jsonrpc_handler(request: Request) -> Response:
        """POST /a2a/{agent_name} — dynamic dispatch to A2A JSON-RPC."""
        scope_error = _missing_scope_response(
            request,
            scope_keys,
            scoping_enabled=scoping_enabled,
        )
        if scope_error is not None:
            return scope_error
        agent_name = request.path_params.get("agent_name", "")
        scope = _extract_scope(dict(request.headers), scope_keys)

        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != (
            "application/json"
        ):
            request_id: str | int | None = None
            try:
                candidate = (await request.json()).get("id")
                if isinstance(candidate, str | int):
                    request_id = candidate
            except (AttributeError, json.JSONDecodeError):
                pass
            return JSONResponse(
                build_error_response(request_id, ContentTypeNotSupportedError()),
                status_code=200,
                headers={"a2a-version": CURRENT_A2A_VERSION},
            )

        try:
            payload = await request.json()
        except json.JSONDecodeError:
            return _jsonrpc_error_response(None, -32700, "Parse error")
        if not isinstance(payload, dict):
            return _jsonrpc_error_response(None, -32600, "Invalid request")
        operation = payload.get("method")
        if operation in ("SendMessage", "SendStreamingMessage"):
            try:
                await limiter.check_rate_limit(budget_key(scope or {}))
            except RateLimitError as exc:
                response = _jsonrpc_error_response(payload.get("id"), -32000, "Rate limit exceeded")
                response.headers["Retry-After"] = str(exc.retry_after)
                return response
        # Look up agent at request time
        agent = await config_store.get_agent_definition(agent_name, scope=scope or None)
        if agent is None or not agent.a2a.exposed or agent.mode == "subagent" or agent.hidden:
            return JSONResponse(
                {"error": "Agent not found"},
                status_code=404,
            )

        # The SDK checks only the major version. This interface supports 1.0
        # semantics, with an optional patch number ignored during negotiation.
        if not _SUPPORTED_VERSION.fullmatch(request.headers.get("a2a-version", "")):
            rpc_id = payload.get("id")
            return JSONResponse(
                build_error_response(
                    rpc_id if isinstance(rpc_id, str | int) else None, VersionNotSupportedError()
                ),
                headers={"a2a-version": CURRENT_A2A_VERSION},
            )

        await retention.maybe_cleanup(agent.name, scope or {})

        known_operations = {
            "SendMessage",
            "SendStreamingMessage",
            "GetTask",
            "ListTasks",
            "CancelTask",
            "SubscribeToTask",
        }
        operation_label = operation if operation in known_operations else "unknown"

        agent = effective_agent(agent, scope)
        card = build_agent_card_for_agent(
            agent,
            _request_base_url(request),
            version,
            security=card_security,
        )
        handler = get_handler(agent, card)
        dispatcher = JsonRpcDispatcher(
            request_handler=handler,
            context_builder=_ScopedCallContextBuilder(scope_keys),
            # Strict A2A 1.0 means the v0.3 compatibility adapter is disabled.
            enable_v0_3_compat=False,
        )
        sdk_request = await _request_for_sdk(
            request,
            _discard_unknown_proto_fields(payload),
        )
        sdk_response = await dispatcher.handle_requests(sdk_request)
        A2A_REQUESTS_TOTAL.labels(operation=operation_label, outcome="handled").inc()
        sdk_response.headers.setdefault("a2a-version", CURRENT_A2A_VERSION)
        if _should_echo_a2ui_activation(request, payload, agent) and not _is_jsonrpc_error(
            sdk_response
        ):
            sdk_response.headers.setdefault(
                "A2A-Extensions",
                "https://a2ui.org/a2a-extension/a2ui/v1.0",
            )
        assert isinstance(sdk_response, Response)
        return sdk_response

    app.routes.append(
        Route(
            path="/.well-known/agent-card.json",
            endpoint=agent_card_handler,
            methods=["GET"],
        )
    )
    app.routes.append(
        Route(
            path="/a2a/{agent_name}/.well-known/agent-card.json",
            endpoint=per_agent_card_handler,
            methods=["GET"],
        )
    )
    app.routes.append(
        Route(
            path="/a2a/{agent_name}",
            endpoint=a2a_jsonrpc_handler,
            methods=["POST"],
        )
    )
    # A2A clients are allowed to normalize an interface URL with a trailing
    # slash. Register both forms explicitly so POST bodies are never sent
    # through Starlette's 307 slash redirect (some conformance clients
    # deliberately do not follow redirects for protocol operations).
    app.routes.append(
        Route(
            path="/a2a/{agent_name}/",
            endpoint=a2a_jsonrpc_handler,
            methods=["POST"],
        )
    )

    logger.info(
        "A2A adapter mounted",
        card_endpoint="/.well-known/agent-card.json",
        per_agent_card_endpoint="/a2a/{agent_name}/.well-known/agent-card.json",
        rpc_endpoint="/a2a/{agent_name}",
        mode="dynamic-dispatch",
    )


def _requested_extensions_from_headers(headers: Any) -> tuple[tuple[str, ...], bool]:
    canonical = headers.get("A2A-Extensions")
    alias = headers.get("X-A2A-Extensions")
    raw = canonical if canonical is not None else alias
    if not raw:
        return (), False
    values = tuple(
        item.strip()
        for item in str(raw).replace("\n", ",").split(",")
        if item.strip()
    )
    return values, canonical is None and alias is not None


def _should_echo_a2ui_activation(request: Request, payload: dict[str, object], agent: Any) -> bool:
    if getattr(agent.a2a, "a2ui", None) is None:
        return False
    requested, _alias = _requested_extensions_from_headers(request.headers)
    if "https://a2ui.org/a2a-extension/a2ui/v1.0" in requested:
        return True
    params = payload.get("params")
    if not isinstance(params, dict):
        return False
    message = params.get("message")
    if not isinstance(message, dict):
        return False
    metadata = message.get("metadata")
    return isinstance(metadata, dict) and "a2uiRendererCapabilities" in metadata


def _is_jsonrpc_error(response: Response) -> bool:
    body = getattr(response, "body", None)
    if not isinstance(body, bytes):
        return False
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return False
    return isinstance(payload, dict) and "error" in payload
