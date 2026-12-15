"""Generic A2A 1.0 outbound peer client tool and pluggable transport."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import quote

import httpx
import structlog
from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from server.app.models import OutboundA2aCallRecord
from server.app.storage.common import canonical_json_digest, effective_scope_key, now_utc_iso

logger = structlog.get_logger(__name__)

PEER_INTERRUPTS = frozenset(
    {"auth_required", "peer_input_required", "peer_working", "delivery_uncertain"}
)

_OUTBOUND_A2A_NS = uuid.UUID("7f3b8c90-4f7a-4b88-9b7a-1c35d4d5a2a0")


@dataclass(frozen=True)
class OutboundA2aTarget:
    """Write-once model-invisible external A2A 1.0 peer target bound to a task."""

    url: str
    did: str | None = None
    idempotent_message_id: bool = False


@dataclass(frozen=True)
class OutboundA2aResult:
    """Normalized A2A 1.0 response returned by an OutboundA2aTransport."""

    state: str  # "completed" | "auth_required" | "working" | "input_required" | "failed"
    task_id: str | None = None
    result: Any = None
    raw_response: dict[str, Any] | None = None


class OutboundA2aPeerError(RuntimeError):
    """Explicit non-retryable peer or policy rejection surfaced cleanly to the caller."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        self.status_code = status_code
        super().__init__(message)


@runtime_checkable
class OutboundA2aTransport(Protocol):
    """Deployment-supplied A2A 1.0 outbound transport."""

    async def send_message(
        self,
        *,
        target: OutboundA2aTarget,
        message_id: str,
        parts: list[dict[str, Any]],
        agent_name: str | None = None,
        run_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> OutboundA2aResult: ...

    async def get_task(
        self,
        *,
        target: OutboundA2aTarget,
        external_task_id: str,
        agent_name: str | None = None,
        run_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> OutboundA2aResult: ...


def _normalize_task_state(raw_state: Any) -> str:
    s = str(raw_state or "").upper()
    if s in {"TASK_STATE_COMPLETED", "COMPLETED"}:
        return "completed"
    if s in {"TASK_STATE_AUTH_REQUIRED", "AUTH_REQUIRED"}:
        return "auth_required"
    if s in {"TASK_STATE_INPUT_REQUIRED", "INPUT_REQUIRED"}:
        return "input_required"
    if s in {"TASK_STATE_SUBMITTED", "SUBMITTED", "TASK_STATE_WORKING", "WORKING"}:
        return "working"
    if s in {
        "TASK_STATE_FAILED",
        "FAILED",
        "TASK_STATE_CANCELED",
        "CANCELED",
        "TASK_STATE_REJECTED",
        "REJECTED",
    }:
        return "failed"
    raise InvalidPeerResponseError("Unknown peer task state")


class InvalidPeerResponseError(OutboundA2aPeerError):
    """The response cannot establish the outcome of a specific operation."""


def parse_a2a_jsonrpc_result(payload: dict[str, Any]) -> OutboundA2aResult:
    """Parse an A2A 1.0 JSON-RPC response (either Task or direct Message)."""
    if "error" in payload and payload["error"] is not None:
        err = payload["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        code = err.get("code") if isinstance(err, dict) else None
        raise OutboundA2aPeerError(f"A2A peer error ({code}): {msg}")

    result = payload.get("result")
    if not isinstance(result, dict):
        raise InvalidPeerResponseError("Invalid A2A JSON-RPC response: missing result object")

    # Direct Message response (no Task envelope)
    if (
        "task" not in result
        and "status" not in result
        and ("role" in result or "parts" in result or "message" in result)
    ):
        msg_obj = result.get("message") if isinstance(result.get("message"), dict) else result
        return OutboundA2aResult(
            state="completed",
            task_id=None,
            result={"kind": "message", "message": msg_obj},
            raw_response=payload,
        )

    raw_task = result.get("task")
    task_obj = raw_task if isinstance(raw_task, dict) else result
    task_id = task_obj.get("id")
    if not isinstance(task_id, str) or not task_id:
        raise InvalidPeerResponseError("Peer task identity is missing")
    status_obj = task_obj.get("status")
    raw_state = status_obj.get("state") if isinstance(status_obj, dict) else None
    state = _normalize_task_state(raw_state)
    return OutboundA2aResult(
        state=state,
        task_id=task_id,
        result={"kind": "task", "task": task_obj},
        raw_response=payload,
    )


@dataclass(frozen=True)
class ExtendedPeerCard:
    """An unverified card and the digest of the exact request sent by this client."""

    card: dict[str, Any]
    request_sha256: str


class _PeerCardTransport:
    async def _exchange(
        self,
        target: OutboundA2aTarget,
        raw_body: bytes,
        *,
        agent_name: str | None,
        run_id: str | None,
        effective_scope: dict[str, str] | None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def _post(
        self,
        target: OutboundA2aTarget,
        rpc: dict[str, Any],
        *,
        agent_name: str | None = None,
        run_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> OutboundA2aResult:
        raw = json.dumps(rpc, separators=(",", ":")).encode("utf-8")
        response = await self._exchange(
            target, raw, agent_name=agent_name, run_id=run_id, effective_scope=effective_scope
        )
        if response.get("jsonrpc") != "2.0" or response.get("id") != rpc["id"]:
            raise InvalidPeerResponseError("Mismatched peer response")
        result = parse_a2a_jsonrpc_result(response)
        params = rpc["params"]
        expected = params.get("id") or params.get("message", {}).get("taskId")
        if expected and result.task_id != expected:
            raise InvalidPeerResponseError("Mismatched peer task")
        return result

    async def send_message(
        self,
        *,
        target: OutboundA2aTarget,
        message_id: str,
        parts: list[dict[str, Any]],
        task_id: str | None = None,
        context_id: str | None = None,
        agent_name: str | None = None,
        run_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> OutboundA2aResult:
        rpc = {
            "jsonrpc": "2.0",
            "id": f"send-{message_id}",
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": message_id,
                    "role": "ROLE_USER",
                    "parts": parts,
                    **({"taskId": task_id} if task_id else {}),
                    **({"contextId": context_id} if context_id else {}),
                }
            },
        }
        return await self._post(
            target=target,
            rpc=rpc,
            agent_name=agent_name,
            run_id=run_id,
            effective_scope=effective_scope,
        )

    async def send_input(
        self, *, external_task_id: str, external_context_id: str | None, **kwargs: Any
    ) -> OutboundA2aResult:
        """Forward a user answer to the original peer task."""
        return await self.send_message(
            task_id=external_task_id, context_id=external_context_id, **kwargs
        )

    async def get_task(
        self,
        *,
        target: OutboundA2aTarget,
        external_task_id: str,
        agent_name: str | None = None,
        run_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> OutboundA2aResult:
        rpc = {
            "jsonrpc": "2.0",
            "id": f"get-{external_task_id}",
            "method": "GetTask",
            "params": {"id": external_task_id},
        }
        return await self._post(
            target=target,
            rpc=rpc,
            agent_name=agent_name,
            run_id=run_id,
            effective_scope=effective_scope,
        )

    async def get_extended_agent_card(
        self,
        *,
        target: OutboundA2aTarget,
        agent_name: str | None = None,
        run_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> ExtendedPeerCard:
        """Fetch a personalized card over the same authenticated route as peer messages."""
        rpc_id = str(uuid.uuid4())
        raw = json.dumps(
            {"jsonrpc": "2.0", "id": rpc_id, "method": "GetExtendedAgentCard", "params": {}},
            separators=(",", ":"),
        ).encode()
        response = await self._exchange(
            target, raw, agent_name=agent_name, run_id=run_id, effective_scope=effective_scope
        )
        if response.get("jsonrpc") != "2.0" or response.get("id") != rpc_id or "error" in response:
            raise OutboundA2aPeerError("Invalid extended card response")
        card = response.get("result")
        if not isinstance(card, dict) or not isinstance(card.get("capabilities"), dict):
            raise OutboundA2aPeerError("Peer did not return an Agent Card")
        return ExtendedPeerCard(card, hashlib.sha256(raw).hexdigest())


class HttpA2aTransport(_PeerCardTransport):
    """Direct A2A 1.0 JSON-RPC HTTP transport (used without AGS or with custom headers)."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        header_provider: Callable[[OutboundA2aTarget, bytes], Awaitable[dict[str, str]]]
        | None = None,
    ) -> None:
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._header_provider = header_provider

    async def _exchange(
        self,
        target: OutboundA2aTarget,
        raw_body: bytes,
        *,
        agent_name: str | None,
        run_id: str | None,
        effective_scope: dict[str, str] | None,
    ) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/a2a+json",
            "A2A-Version": "1.0",
        }
        if self._header_provider is not None:
            headers.update(await self._header_provider(target, raw_body))

        if self._http_client is not None:
            resp = await self._http_client.post(
                target.url,
                content=raw_body,
                headers=headers,
                timeout=self._timeout_seconds,
            )
        else:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                resp = await client.post(target.url, content=raw_body, headers=headers)

        if resp.status_code in {400, 401, 403, 404, 409, 422, 429}:
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("error"):
                    return body
            except Exception:
                pass
            raise OutboundA2aPeerError(
                f"A2A peer rejected request with HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise InvalidPeerResponseError("A2A peer returned non-object JSON")
        return body


class AgentgatewayOutboundA2aTransport(_PeerCardTransport):
    """Deployment transport routing outbound A2A calls through Agentgateway -> AGS."""

    def __init__(
        self,
        gateway_url: str,
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        bearer_token_provider: Callable[[], Awaitable[str | None]] | None = None,
    ) -> None:
        self._gateway_url = gateway_url
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._bearer_token_provider = bearer_token_provider

    async def _exchange(
        self,
        target: OutboundA2aTarget,
        raw_body: bytes,
        *,
        agent_name: str | None,
        run_id: str | None,
        effective_scope: dict[str, str] | None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {
            "Content-Type": "application/a2a+json",
            "A2A-Version": "1.0",
            "x-outbound-target-url": target.url,
        }
        if target.did:
            headers["x-outbound-target-did"] = target.did
        agent_id = (effective_scope or {}).get("agent_id") or agent_name
        if agent_id:
            headers["x-cognition-agent-id"] = agent_id
        if run_id:
            headers["x-cognition-run-id"] = run_id
        if effective_scope:
            for k, v in effective_scope.items():
                headers[f"x-cognition-scope-{k.replace('_', '-')}"] = v
        if self._bearer_token_provider is not None:
            token = await self._bearer_token_provider()
            if token:
                headers["Authorization"] = f"Bearer {token}"

        target_endpoint = self._gateway_url.rstrip("/")
        if target_endpoint.endswith("/outbound-a2a") and agent_id:
            if agent_id in {".", ".."}:
                raise ValueError("Invalid scoped gateway agent identifier")
            target_endpoint = f"{target_endpoint}/{quote(agent_id, safe='')}/a2a"

        if self._http_client is not None:
            resp = await self._http_client.post(
                target_endpoint,
                content=raw_body,
                headers=headers,
                timeout=self._timeout_seconds,
            )
        else:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                resp = await client.post(target_endpoint, content=raw_body, headers=headers)

        if resp.status_code in {400, 401, 403, 404, 409, 422, 429}:
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("error"):
                    return body
            except Exception:
                pass
            raise OutboundA2aPeerError(
                f"Outbound gateway rejected request with HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise InvalidPeerResponseError("Outbound gateway returned non-object JSON")
        return body


class _A2aPeerSendInput(BaseModel):
    """Input schema exposed to the LLM (zero target URL or DID parameters)."""

    parts: list[dict[str, Any]] | None = Field(
        default=None,
        description="Structured A2A 1.0 message parts (e.g. [{'data': {...}}] or [{'text': '...'}]).",
    )
    data: dict[str, Any] | None = Field(
        default=None,
        description="Convenience structured JSON payload wrapped as a single A2A DataPart.",
    )
    text: str | None = Field(
        default=None,
        description="Convenience text payload wrapped as a single A2A TextPart.",
    )


def new_peer_call(
    *,
    thread_id: str,
    session_id: str,
    task_id: str,
    tool_call_id: str,
    scope: dict[str, str] | None,
    target: OutboundA2aTarget,
    parts: list[dict[str, Any]],
) -> OutboundA2aCallRecord:
    """Identify a logical effect across attempts without persisting the request body."""
    scope_key = effective_scope_key(scope)
    operation_id = canonical_json_digest([scope_key, session_id, thread_id, task_id, tool_call_id])
    now = now_utc_iso()
    return OutboundA2aCallRecord(
        thread_id=thread_id,
        session_id=session_id,
        task_id=task_id,
        scope_key=scope_key,
        operation_id=operation_id,
        tool_call_id=tool_call_id,
        target_digest=canonical_json_digest([target.url, target.did]),
        request_digest=canonical_json_digest(parts),
        message_id=str(uuid.uuid5(_OUTBOUND_A2A_NS, operation_id)),
        created_at=now,
        updated_at=now,
        status="delivery_uncertain",
    )


def _peer_outcome(
    call: OutboundA2aCallRecord, response: OutboundA2aResult
) -> OutboundA2aCallRecord:
    """Validate identity before accepting a transition or exposing a result."""
    if call.external_task_id and response.task_id != call.external_task_id:
        raise InvalidPeerResponseError("Peer changed task identity")
    result = response.result
    task = result.get("task", {}) if isinstance(result, dict) else {}
    if not isinstance(task, dict):
        raise InvalidPeerResponseError("Invalid task result")
    context_id = task.get("contextId")
    if context_id is not None and (
        not isinstance(context_id, str) or not 0 < len(context_id) <= 200
    ):
        raise InvalidPeerResponseError("Invalid peer context identity")
    if response.task_id is not None and not 0 < len(response.task_id) <= 200:
        raise InvalidPeerResponseError("Invalid peer task identity")
    if context_id and call.external_context_id and context_id != call.external_context_id:
        raise InvalidPeerResponseError("Peer changed context identity")
    state = response.state
    if state in {"completed", "failed"}:
        if task:
            # Omit peer history and task-level metadata from the replay cache.
            result = {
                "kind": "task",
                "task": {
                    k: task[k] for k in ("id", "contextId", "status", "artifacts") if k in task
                },
            }
        saved = {"status": state, "result": result}
    elif state in {"auth_required", "input_required", "working"} and response.task_id:
        saved = {}
        if state == "input_required":
            status = task.get("status", {})
            message = status.get("message", {}) if isinstance(status, dict) else {}
            parts = message.get("parts", []) if isinstance(message, dict) else []
            if not isinstance(parts, list):
                raise InvalidPeerResponseError("Invalid peer input request")
            saved["question"] = " ".join(
                p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)
            )[:1024]
    else:
        raise InvalidPeerResponseError("Invalid peer task state or identity")
    return replace(
        call,
        status=state,
        result_json=saved,
        external_task_id=response.task_id,
        external_context_id=context_id or call.external_context_id,
    )


def create_a2a_peer_send_tool(
    *,
    poll_interval_seconds: float = 0.05,
    max_working_polls: int = 20,
) -> BaseTool:
    """Create the generic host-side A2A 1.0 peer invocation tool."""

    async def a2a_peer_send(
        runtime: ToolRuntime[Any, Any],
        parts: list[dict[str, Any]] | None = None,
        data: dict[str, Any] | None = None,
        text: str | None = None,
    ) -> dict[str, Any]:
        ctx = getattr(runtime, "context", None)
        if ctx is None:
            raise RuntimeError("CognitionContext is required for a2a_peer_send")

        target = getattr(ctx, "outbound_a2a_target", None)
        raw_transport = getattr(ctx, "outbound_a2a_transport", None)
        store = getattr(ctx, "outbound_a2a_store", None)
        if not isinstance(target, OutboundA2aTarget):
            raise ValueError("No outbound A2A target is bound to this task")
        if not isinstance(raw_transport, OutboundA2aTransport):
            raise RuntimeError("No OutboundA2aTransport is configured for this runtime")
        transport: OutboundA2aTransport = raw_transport
        if store is None:
            raise RuntimeError("No storage backend is available for outbound A2A state")

        thread_id = getattr(ctx, "thread_id", None)
        if not thread_id:
            configurable = (getattr(runtime, "config", None) or {}).get("configurable", {})
            thread_id = configurable.get("thread_id")
        tool_call_id = getattr(runtime, "tool_call_id", None)
        if not thread_id or not tool_call_id:
            raise RuntimeError("thread_id and tool_call_id are required for outbound A2A tracking")

        agent_name = getattr(ctx, "agent_name", None)
        run_id = getattr(ctx, "run_id", None)
        effective_scope = getattr(ctx, "effective_scope", None)

        resolved_parts: list[dict[str, Any]] = []
        if parts:
            resolved_parts.extend(parts)
        elif data is not None:
            resolved_parts.append({"data": data})
        elif text is not None:
            resolved_parts.append({"text": text})
        else:
            raise ValueError("a2a_peer_send requires parts, data, or text")

        task_id = getattr(ctx, "task_id", None)
        session_id = getattr(ctx, "session_id", None)
        if not task_id or not session_id:
            raise ValueError("A bound task and session are required for outbound A2A")
        call = new_peer_call(
            thread_id=thread_id,
            session_id=session_id,
            task_id=task_id,
            tool_call_id=tool_call_id,
            scope=effective_scope,
            target=target,
            parts=resolved_parts,
        )
        record, claimed = await store.claim_outbound_a2a_call(call)
        if record.status in {"completed", "failed"}:
            return dict(record.result_json)
        options: dict[str, Any] = {
            "target": target,
            "agent_name": agent_name,
            "run_id": run_id,
            "effective_scope": effective_scope,
        }

        send_input = getattr(transport, "send_input", None)

        async def exchange(
            action: Literal["send", "input", "poll"], *, answer: str | None = None
        ) -> None:
            nonlocal record
            try:
                if action == "send":
                    reply = await transport.send_message(
                        **options,
                        message_id=record.message_id,
                        parts=resolved_parts,
                    )
                elif action == "input":
                    if not callable(send_input) or not answer:
                        raise RuntimeError("Peer input unavailable")
                    reply = await send_input(
                        **options,
                        external_task_id=record.external_task_id,
                        external_context_id=record.external_context_id,
                        message_id=str(
                            uuid.uuid5(
                                _OUTBOUND_A2A_NS, f"{record.operation_id}:{record.resume_count}"
                            )
                        ),
                        parts=[{"text": answer}],
                    )
                else:
                    reply = await transport.get_task(
                        **options,
                        external_task_id=record.external_task_id,
                    )
                next_record = _peer_outcome(record, reply)
                if next_record.status == "input_required" and not callable(send_input):
                    next_record = replace(
                        next_record,
                        status="failed",
                        result_json={
                            "status": "failed",
                            "error": "Peer input unsupported by transport",
                        },
                    )
            except (httpx.HTTPError, TimeoutError, InvalidPeerResponseError, json.JSONDecodeError):
                # A failed read is safe to repeat. A failed write may have taken effect.
                next_record = replace(
                    record,
                    status="waiting" if action == "poll" else "delivery_uncertain",
                    result_json=None,
                )
            except OutboundA2aPeerError:
                next_record = replace(
                    record,
                    status="failed",
                    result_json={
                        "status": "failed",
                        "error": "Peer rejected the request",
                    },
                )
            record = await store.update_outbound_a2a_call(next_record)

        # The claim records uncertainty before dispatch. Only its winner can
        # send. A replay never overwrites a worker still awaiting the response.
        if claimed:
            await exchange("send")

        # LangGraph replays interrupt answers by position when it restarts a tool.
        # Consume answers already applied before asking for a new one.
        consumed = 0
        while record.status not in {"completed", "failed"}:
            for _ in range(max_working_polls):
                if record.status != "working":
                    break
                await asyncio.sleep(poll_interval_seconds)
                await exchange("poll")
            if record.status in {"completed", "failed"}:
                break
            if record.status == "working":
                record = await store.update_outbound_a2a_call(replace(record, status="waiting"))
            kind = {
                "waiting": "peer_working",
                "auth_required": "auth_required",
                "input_required": "peer_input_required",
                "delivery_uncertain": "delivery_uncertain",
            }[record.status]
            pause = {
                "kind": kind,
                "task_id": task_id,
                "external_task_id": record.external_task_id,
                "message_id": record.message_id,
                "question": (record.result_json or {}).get("question"),
                "retry_allowed": target.idempotent_message_id and not record.external_task_id,
            }
            while consumed < record.resume_count:
                interrupt(pause)
                consumed += 1
            resumed = interrupt(pause)
            consumed += 1
            answer = resumed.get("input") if isinstance(resumed, dict) else resumed
            record = replace(record, resume_count=consumed)
            if kind == "peer_input_required":
                if isinstance(answer, str) and answer.strip():
                    record = await store.update_outbound_a2a_call(
                        replace(record, status="delivery_uncertain", result_json=None)
                    )
                    await exchange("input", answer=answer)
                else:
                    record = await store.update_outbound_a2a_call(record)
            elif record.external_task_id:
                await exchange("poll")
            elif pause["retry_allowed"] and answer == "retry":
                record = await store.update_outbound_a2a_call(
                    replace(record, status="delivery_uncertain")
                )
                await exchange("send")
            else:
                record = await store.update_outbound_a2a_call(record)
        return dict(record.result_json)

    return StructuredTool.from_function(
        coroutine=a2a_peer_send,
        name="a2a_peer_send",
        description=(
            "Send a structured A2A 1.0 message to the external peer bound to this job. "
            "Do not pass URLs or peer identifiers; the runtime routes to the job's bound peer."
        ),
        args_schema=_A2aPeerSendInput,
    )
