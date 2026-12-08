"""Generic A2A 1.0 outbound peer client tool and pluggable transport."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote

import httpx
import structlog
from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import interrupt
from pydantic import BaseModel, Field

logger = structlog.get_logger(__name__)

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
    return "failed"


def parse_a2a_jsonrpc_result(payload: dict[str, Any]) -> OutboundA2aResult:
    """Parse an A2A 1.0 JSON-RPC response (either Task or direct Message)."""
    if "error" in payload and payload["error"] is not None:
        err = payload["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        code = err.get("code") if isinstance(err, dict) else None
        raise OutboundA2aPeerError(f"A2A peer error ({code}): {msg}")

    result = payload.get("result")
    if not isinstance(result, dict):
        raise OutboundA2aPeerError("Invalid A2A JSON-RPC response: missing result object")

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
    status_obj = task_obj.get("status")
    raw_state = status_obj.get("state") if isinstance(status_obj, dict) else None
    state = _normalize_task_state(raw_state)
    return OutboundA2aResult(
        state=state,
        task_id=str(task_id) if task_id is not None else None,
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
        return parse_a2a_jsonrpc_result(response)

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
            raise OutboundA2aPeerError("A2A peer returned non-object JSON")
        return body

    async def send_message(
        self,
        *,
        target: OutboundA2aTarget,
        message_id: str,
        parts: list[dict[str, Any]],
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
                }
            },
        }
        return await self._post(target, rpc)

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
        return await self._post(target, rpc)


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
            raise OutboundA2aPeerError("Outbound gateway returned non-object JSON")
        return body

    async def send_message(
        self,
        *,
        target: OutboundA2aTarget,
        message_id: str,
        parts: list[dict[str, Any]],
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

        message_id = str(uuid.uuid5(_OUTBOUND_A2A_NS, f"{thread_id}:{tool_call_id}"))
        record, claimed = await store.claim_outbound_a2a_call(thread_id, tool_call_id, message_id)

        # 1. Short-circuit replay if this tool call already completed or terminally failed.
        if record.status in {"completed", "failed"} and record.result_json is not None:
            return dict(record.result_json)

        async def _poll_until_settled(external_task_id: str) -> OutboundA2aResult:
            latest = OutboundA2aResult(state="working", task_id=external_task_id)
            for _ in range(max_working_polls):
                latest = await transport.get_task(
                    target=target,
                    external_task_id=external_task_id,
                    agent_name=agent_name,
                    run_id=run_id,
                    effective_scope=effective_scope,
                )
                if latest.state != "working":
                    return latest
                await asyncio.sleep(poll_interval_seconds)
            return latest

        # 2. First dispatch (or safe idempotent retry after crash before response was saved).
        if record.status == "pending_send":
            if not claimed and not target.idempotent_message_id:
                return {
                    "status": "delivery_uncertain",
                    "message_id": record.message_id,
                }
            try:
                resp = await transport.send_message(
                    target=target,
                    message_id=record.message_id,
                    parts=resolved_parts,
                    agent_name=agent_name,
                    run_id=run_id,
                    effective_scope=effective_scope,
                )
            except OutboundA2aPeerError as exc:
                failure = {"status": "failed", "error": str(exc)}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="failed",
                    result_json=failure,
                )
                return failure

            if resp.state == "completed":
                out = {"status": "completed", "result": resp.result}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="completed",
                    external_task_id=resp.task_id,
                    result_json=out,
                )
                return out
            if resp.state == "failed":
                out = {"status": "failed", "result": resp.result}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="failed",
                    external_task_id=resp.task_id,
                    result_json=out,
                )
                return out
            if resp.state == "working":
                if not resp.task_id:
                    raise RuntimeError("Remote A2A peer returned working without task.id")
                record = await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="in_progress",
                    external_task_id=resp.task_id,
                )
            elif resp.state in {"auth_required", "input_required"}:
                if not resp.task_id:
                    raise RuntimeError("Remote A2A peer returned auth_required without task.id")
                record = await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="auth_required",
                    external_task_id=resp.task_id,
                )

        # 3. Poll if remote task was left in_progress.
        if record.status == "in_progress":
            if not record.external_task_id:
                raise RuntimeError("in_progress outbound A2A call missing external_task_id")
            settled = await _poll_until_settled(record.external_task_id)
            if settled.state == "completed":
                out = {"status": "completed", "result": settled.result}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="completed",
                    result_json=out,
                )
                return out
            if settled.state == "failed":
                out = {"status": "failed", "result": settled.result}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="failed",
                    result_json=out,
                )
                return out
            if settled.state in {"auth_required", "input_required"}:
                record = await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="auth_required",
                )
            else:
                return {"status": "in_progress", "external_task_id": record.external_task_id}

        # 4. Pause on auth_required and recover remote task on resume.
        while record.status == "auth_required":
            if not record.external_task_id:
                raise RuntimeError("auth_required outbound A2A call missing external_task_id")
            interrupt(
                {
                    "kind": "auth_required",
                    "external_task_id": record.external_task_id,
                    "message_id": record.message_id,
                }
            )
            try:
                resumed = await transport.get_task(
                    target=target,
                    external_task_id=record.external_task_id,
                    agent_name=agent_name,
                    run_id=run_id,
                    effective_scope=effective_scope,
                )
            except OutboundA2aPeerError as exc:
                failure = {"status": "failed", "error": str(exc)}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="failed",
                    result_json=failure,
                )
                return failure

            if resumed.state == "working":
                resumed = await _poll_until_settled(record.external_task_id)

            if resumed.state == "completed":
                out = {"status": "completed", "result": resumed.result}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="completed",
                    result_json=out,
                )
                return out
            if resumed.state == "failed":
                out = {"status": "failed", "result": resumed.result}
                await store.update_outbound_a2a_call(
                    thread_id,
                    tool_call_id,
                    status="failed",
                    result_json=out,
                )
                return out
            if resumed.state in {"auth_required", "input_required"}:
                # Early wake-up before remote peer finished approval: stay in auth_required.
                continue
            return {"status": "in_progress", "external_task_id": record.external_task_id}

        return {"status": record.status, "external_task_id": record.external_task_id}

    return StructuredTool.from_function(
        coroutine=a2a_peer_send,
        name="a2a_peer_send",
        description=(
            "Send a structured A2A 1.0 message to the external peer bound to this job. "
            "Do not pass URLs or peer identifiers; the runtime routes to the job's bound peer."
        ),
        args_schema=_A2aPeerSendInput,
    )
