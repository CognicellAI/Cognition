"""Tests for generic outbound A2A 1.0 peer invocation, pause/resume, and transport portability."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.types import Command

from server.app.agent.cognition_agent import (
    CognitionAgentParams,
    CognitionContext,
    create_cognition_agent,
)
from server.app.agent.outbound_a2a import (
    AgentgatewayOutboundA2aTransport,
    HttpA2aTransport,
    OutboundA2aTarget,
    new_peer_call,
)
from server.app.agent.runtime import DeepAgentRuntime, InterruptEvent
from server.app.llm.deep_agent_service import SessionAgentManager
from server.app.protocols.a2a.outbound_peer import OUTBOUND_PEER_EXTENSION_URI
from server.app.protocols.a2a.routes import mount_a2a_routes
from server.app.settings import Settings
from server.app.storage.artifact_store import MemoryArtifactStore
from server.app.storage.config_registry import MemoryConfigRegistry
from server.app.storage.config_store import DefaultConfigStore
from server.app.storage.sqlite import SqliteStorageBackend


def _make_fake_model(responses: list[AIMessage], *, seen_prompt_texts: list[str] | None = None) -> Any:
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    class _Model(GenericFakeChatModel):
        bound_tool_names: list[str] = []

        def bind_tools(self, tools, **kwargs):
            self.bound_tool_names = [getattr(t, "name", str(t)) for t in tools]
            return self

        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
            if seen_prompt_texts is not None:
                seen_prompt_texts.extend(str(message.content) for message in messages)
            chat_result = self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
            msg = chat_result.generations[0].message
            assert isinstance(msg, AIMessage)
            tc_chunks = [
                {
                    "name": tc["name"],
                    "args": json.dumps(tc["args"]),
                    "id": tc["id"],
                    "index": idx,
                }
                for idx, tc in enumerate(msg.tool_calls or [])
            ]
            chunk = ChatGenerationChunk(
                message=AIMessageChunk(
                    content=msg.content or "",
                    id=msg.id,
                    tool_call_chunks=tc_chunks,
                    chunk_position="last",
                )
            )
            yield chunk

    return _Model(messages=iter(responses))


class _FakeNonWalletA2aPeer:
    """Tiny generic A2A 1.0 JSON-RPC peer (AGS and Signet completely absent)."""

    def __init__(self, *, mode: str = "auth_required_then_complete") -> None:
        self.mode = mode
        self.send_calls: list[dict[str, Any]] = []
        self.get_calls: list[str] = []
        self.tasks: dict[str, dict[str, Any]] = {}
        self.approved = False
        self.early_auth_remaining = 0
        self.working_polls_remaining = 0

    def app(self) -> FastAPI:
        peer = self
        api = FastAPI()

        @api.post("/a2a")
        async def handle_rpc(request: Request) -> JSONResponse:
            body = await request.json()
            method = body.get("method")
            rpc_id = body.get("id")
            if method == "SendMessage":
                msg = body["params"]["message"]
                peer.send_calls.append(body)
                msg_id = msg["messageId"]
                if peer.mode == "timeout" or (peer.mode == "retry" and len(peer.send_calls) == 1):
                    raise httpx.ReadTimeout("No confirmation from peer")
                if peer.mode == "input":
                    task_id = "peer-task"
                    state = "TASK_STATE_INPUT_REQUIRED" if len(peer.send_calls) < 3 else "TASK_STATE_COMPLETED"
                    return JSONResponse({
                        "jsonrpc": "2.0", "id": rpc_id,
                        "result": {"task": {
                            "id": task_id, "contextId": "peer-context",
                            "status": {"state": state, "message": {"parts": [{"text": "Which quarter?"}]}},
                        }},
                    })
                if peer.mode in {"direct_message", "retry"}:
                    return JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "role": "ROLE_AGENT",
                                "parts": [{"text": "Direct message from partner peer"}],
                            },
                        }
                    )
                task_id = f"remote-task-{len(peer.tasks) + 1}"
                if peer.mode == "working_then_complete":
                    peer.tasks[task_id] = {
                        "id": task_id,
                        "status": {"state": "TASK_STATE_WORKING"},
                    }
                    return JSONResponse(
                        {"jsonrpc": "2.0", "id": rpc_id, "result": {"task": peer.tasks[task_id]}}
                    )
                if peer.mode == "completed":
                    peer.tasks[task_id] = {
                        "id": task_id,
                        "status": {"state": "TASK_STATE_COMPLETED"},
                        "artifacts": [{"parts": [{"data": {"approved": True, "msgId": msg_id}}]}],
                    }
                    return JSONResponse(
                        {"jsonrpc": "2.0", "id": rpc_id, "result": {"task": peer.tasks[task_id]}}
                    )
                peer.tasks[task_id] = {
                    "id": task_id,
                    "status": {"state": "TASK_STATE_AUTH_REQUIRED"},
                    "metadata": {"message_id": msg_id},
                }
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": rpc_id, "result": {"task": peer.tasks[task_id]}}
                )

            if method == "GetTask":
                task_id = body["params"]["id"]
                peer.get_calls.append(task_id)
                if peer.early_auth_remaining > 0:
                    peer.early_auth_remaining -= 1
                    return JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "id": task_id,
                                "status": {"state": "TASK_STATE_AUTH_REQUIRED"},
                            },
                        }
                    )
                if peer.working_polls_remaining > 0:
                    peer.working_polls_remaining -= 1
                    return JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "id": task_id,
                                "status": {"state": "TASK_STATE_WORKING"},
                            },
                        }
                    )
                if peer.approved or peer.mode == "working_then_complete":
                    return JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "id": task_id,
                                "status": {"state": "TASK_STATE_COMPLETED"},
                                "artifacts": [
                                    {"parts": [{"data": {"finding": "ok", "source": "partner"}}]}
                                ],
                            },
                        }
                    )
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {"id": task_id, "status": {"state": "TASK_STATE_AUTH_REQUIRED"}},
                    }
                )
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": "unknown"}})

        return api


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auth_required_then_complete", "input", "working_then_complete", "timeout", "retry"])
async def test_standalone_outbound_a2a_pause_and_resume(
    tmp_path, mode,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check authorization, input, polling and uncertain delivery through mounted routes."""
    peer = _FakeNonWalletA2aPeer(mode=mode)
    if mode == "working_then_complete":
        peer.working_polls_remaining = 20
    peer_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=peer.app()),
        base_url="https://partner-a.example",
    )
    other_peer = _FakeNonWalletA2aPeer(mode="completed")
    transport = HttpA2aTransport(http_client=peer_client)

    store = SqliteStorageBackend(
        connection_string=str(tmp_path / "cognition.db"),
        workspace_path=str(tmp_path),
    )
    await store.initialize()
    try:
        config_store = DefaultConfigStore(MemoryConfigRegistry())
        await config_store.upsert_agent(
            "assistant",
            {"account": "acme", "api_client_id": "finbrief-backend"},
            {
                "name": "assistant",
                "system_prompt": "Helpful",
                "mode": "primary",
                "a2a": {
                    "exposed": True,
                    "default_input_modes": ["text/plain", "application/json"],
                    "outbound_peer": {
                        "enabled": True,
                        "allowed_api_clients": ["finbrief-backend"],
                    },
                },
            },
        )
        await config_store.upsert_agent(
            "assistant",
            {"account": "acme", "api_client_id": "other-client"},
            {
                "name": "assistant",
                "system_prompt": "Helpful",
                "mode": "primary",
                "a2a": {
                    "exposed": True,
                    "default_input_modes": ["text/plain", "application/json"],
                    "outbound_peer": {
                        "enabled": True,
                        "allowed_api_clients": ["finbrief-backend"],
                    },
                },
            },
        )
        settings = Settings.model_validate(
            {
                "workspace_path": tmp_path,
                "unsafe_local_execution": True,
                "scoping_enabled": True,
                "scope_keys": ["account", "api_client_id"],
                "outbound_a2a_enabled": True,
                "outbound_a2a_peer_idempotent_message_id": mode == "retry",
            }
        )
        manager = SessionAgentManager(
            settings=settings,
            storage_backend=store,
            config_store=config_store,
            artifact_store=MemoryArtifactStore(),
            outbound_a2a_transport=transport,
        )

        # Deterministic model: capture prompt messages to prove extension metadata is stripped!
        seen_prompt_texts: list[str] = []
        fake_model = _make_fake_model(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "a2a_peer_send",
                            "args": {"data": {"op": "partner.check", "item": "q4"}},
                            "id": "call_outbound_1",
                        }
                    ],
                ),
                AIMessage(content="Partner approved and returned finding: ok."),
            ],
            seen_prompt_texts=seen_prompt_texts,
        )


        async def _fake_resolve_model(self, **kwargs):
            return (fake_model, "mock", "mock-1", 25)

        monkeypatch.setattr(
            "server.app.llm.deep_agent_service.DeepAgentStreamingService._resolve_model",
            _fake_resolve_model,
        )

        app = FastAPI()
        await mount_a2a_routes(
            app,
            settings=settings,
            config_store=config_store,
            session_agent_manager=manager,
            store=store,
            version="0.17.3",
            artifact_store=MemoryArtifactStore(),
        )
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://cognition.local",
            headers={
                "A2A-Version": "1.0",
                "X-Cognition-Scope-Account": "acme",
                "X-Cognition-Scope-Api-Client-Id": "finbrief-backend",
            },
        )

        async with client, peer_client:
            # 0. Agent Card advertises the outbound-peer A2A extension.
            card_resp = await client.get("/a2a/assistant/.well-known/agent-card.json")
            assert card_resp.status_code == 200
            ext_uris = [e["uri"] for e in card_resp.json()["capabilities"]["extensions"]]
            assert OUTBOUND_PEER_EXTENSION_URI in ext_uris

            # The deployment can disable a configured peer, including discovery.
            settings.outbound_a2a_enabled = False
            disabled_card = await client.get("/a2a/assistant/.well-known/agent-card.json")
            assert OUTBOUND_PEER_EXTENSION_URI not in disabled_card.text
            denied = await client.post(
                "/a2a/assistant",
                headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                json={
                    "jsonrpc": "2.0", "id": "off", "method": "SendMessage",
                    "params": {"message": {
                        "messageId": "disabled", "role": "ROLE_USER",
                        "metadata": {OUTBOUND_PEER_EXTENSION_URI: {"url": "https://peer.example/a2a"}},
                        "parts": [{"text": "disabled"}],
                    }},
                },
            )
            assert denied.json()["error"]["code"] == -32602
            assert not peer.send_calls
            settings.outbound_a2a_enabled = True
            settings.blocked_tools = ["a2a_peer_send"]
            blocked_card = await client.get("/a2a/assistant/.well-known/agent-card.json")
            assert OUTBOUND_PEER_EXTENSION_URI not in blocked_card.text
            settings.blocked_tools = []

            # 0b. Unauthorized API client is rejected (-32602).
            unauth = await client.post(
                "/a2a/assistant",
                headers={
                    "X-Cognition-Scope-Api-Client-Id": "other-client",
                    "A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI,
                },
                json={
                    "jsonrpc": "2.0",
                    "id": "r0",
                    "method": "SendMessage",
                    "params": {
                        "message": {
                            "messageId": "m-unauth",
                            "role": "ROLE_USER",
                            "metadata": {
                                OUTBOUND_PEER_EXTENSION_URI: {"url": "https://partner-a.example/a2a"}
                            },
                            "parts": [{"text": "Unauthorized steer"}],
                        }
                    },
                },
            )
            assert unauth.json()["error"]["code"] == -32602

            # 1. Start task bound to partner-a.example/a2a via A2A extension (stripped from prompt).
            resp1 = await client.post(
                "/a2a/assistant",
                headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                json={
                    "jsonrpc": "2.0",
                    "id": "r1",
                    "method": "SendMessage",
                    "params": {
                        "message": {
                            "messageId": "m-run-1",
                            "role": "ROLE_USER",
                            "metadata": {
                                OUTBOUND_PEER_EXTENSION_URI: {
                                    "url": "https://partner-a.example/a2a",
                                    "idempotent_message_id": True,
                                }
                            },
                            "parts": [{"text": "Ask partner for Q4 status"}],
                        }
                    },
                },
            )
            assert resp1.status_code == 200
            task1 = resp1.json()["result"]["task"]
            async def answer(text, index):
                response = await client.post("/a2a/assistant", json={
                    "jsonrpc": "2.0", "id": f"resume-{index}", "method": "SendMessage",
                    "params": {"message": {
                        "messageId": f"answer-{index}", "taskId": task1["id"],
                        "contextId": task1["contextId"], "role": "ROLE_USER", "parts": [{"text": text}],
                    }},
                })
                return response.json()["result"]["task"]

            if mode != "auth_required_then_complete":
                assert task1["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
                assert len(peer.send_calls) == 1
                if mode == "input":
                    assert "Which quarter?" in str(task1["status"])
                    first = await answer("Q4", 1)
                    assert first["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
                    done = await answer("Q3", 2)
                    assert done["status"]["state"] == "TASK_STATE_COMPLETED"
                    sent = [r["params"]["message"] for r in peer.send_calls]
                    assert len({m["messageId"] for m in sent}) == 3
                    assert [m["parts"] for m in sent[1:]] == [[{"text": "Q4"}], [{"text": "Q3"}]]
                    assert all(m["taskId"] == "peer-task" and m["contextId"] == "peer-context" for m in sent[1:])
                    assert not peer.get_calls
                elif mode == "retry":
                    assert "uncertain" in str(task1["status"])
                    done = await answer("retry", 1)
                    assert done["status"]["state"] == "TASK_STATE_COMPLETED"
                    assert len(peer.send_calls) == 2 and peer.send_calls[0] == peer.send_calls[1]
                elif mode == "timeout":
                    assert "uncertain" in str(task1["status"])
                    retry = await answer("retry", 1)
                    assert retry["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
                    assert len(peer.send_calls) == 1 and not peer.get_calls
                else:
                    assert "still working" in str(task1["status"])
                    assert len(peer.get_calls) == 20
                    done = await answer("refresh", 1)
                    assert done["status"]["state"] == "TASK_STATE_COMPLETED"
                    assert len(peer.send_calls) == 1 and len(peer.get_calls) == 21
                return
            assert task1["status"]["state"] == "TASK_STATE_AUTH_REQUIRED"
            assert len(peer.send_calls) == 1
            assert len(peer.get_calls) == 0
            assert not any("partner-a.example" in txt for txt in seen_prompt_texts)

            # A context ID alone does not authorize continuation. Revocation also
            # applies when the sender omits the optional extension.
            for revoked in (False, True):
                settings.outbound_a2a_enabled = not revoked
                reply = await client.post(
                    "/a2a/assistant",
                    json={
                        "jsonrpc": "2.0", "id": "new", "method": "SendMessage",
                        "params": {"message": {
                            "messageId": f"other-{revoked}",
                            "contextId": task1["contextId"],
                            **({"taskId": task1["id"]} if revoked else {}),
                            "role": "ROLE_USER", "parts": [{"text": "Another task"}],
                        }},
                    },
                )
                assert "error" in reply.json()
                assert len(peer.send_calls) == 1 and not peer.get_calls
            settings.outbound_a2a_enabled = True

            # 2. Remote peer approves.
            peer.approved = True

            # 3a. Continuation trying to switch to a different outbound peer MUST be rejected (-32602).
            mismatch = await client.post(
                "/a2a/assistant",
                headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                json={
                    "jsonrpc": "2.0",
                    "id": "r2-bad",
                    "method": "SendMessage",
                    "params": {
                        "message": {
                            "messageId": "m-run-2-bad",
                            "taskId": task1["id"],
                            "contextId": task1["contextId"],
                            "role": "ROLE_USER",
                            "metadata": {
                                OUTBOUND_PEER_EXTENSION_URI: {
                                    "url": "https://attacker-other.example/a2a"
                                }
                            },
                            "parts": [{"text": "Switch peer"}],
                        }
                    },
                },
            )
            assert mismatch.json()["error"]["code"] == -32602

            # 3b. Valid continuation resumes against the originally pinned target with 0 extra SendMessage!
            resp2 = await client.post(
                "/a2a/assistant",
                json={
                    "jsonrpc": "2.0",
                    "id": "r2",
                    "method": "SendMessage",
                    "params": {
                        "message": {
                            "messageId": "m-run-2",
                            "taskId": task1["id"],
                            "contextId": task1["contextId"],
                            "role": "ROLE_USER",
                            "parts": [{"text": "Resume after approval"}],
                        }
                    },
                },
            )
            assert resp2.status_code == 200
            task2 = resp2.json()["result"]["task"]
            assert task2["id"] == task1["id"]
            assert task2["status"]["state"] == "TASK_STATE_COMPLETED"
            assert len(peer.send_calls) == 1
            assert len(peer.get_calls) == 1
            assert len(other_peer.send_calls) == 0
            text_out = task2["artifacts"][0]["parts"][0]["text"]
            assert "Partner approved" in text_out
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_outbound_a2a_direct_message_crash_replay_and_delivery_uncertain(tmp_path) -> None:
    """Covers direct A2A Message responses, short-circuit replay after completed DB commit,
    and honest delivery_uncertain vs idempotent retry on lost SendMessage response.
    """
    peer = _FakeNonWalletA2aPeer(mode="direct_message")
    peer_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=peer.app()),
        base_url="https://partner.example",
    )
    transport = HttpA2aTransport(http_client=peer_client)
    store = SqliteStorageBackend(
        connection_string=str(tmp_path / "direct.db"),
        workspace_path=str(tmp_path),
    )
    await store.initialize()
    try:
        async with peer_client:
            # 1. Direct Message response through real Deep Agents tool execution.
            model1 = _make_fake_model(
                [
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "a2a_peer_send", "args": {"text": "ping"}, "id": "tc_direct_1"}],
                    ),
                    AIMessage(content="Got direct reply."),
                ]
            )
            settings = Settings.model_validate(
                {
                    "workspace_path": tmp_path,
                    "unsafe_local_execution": True,
                    "outbound_a2a_enabled": True,
                }
            )
            checkpointer = await store.get_checkpointer()
            created = await create_cognition_agent(
                CognitionAgentParams(
                    project_path=tmp_path,
                    model=model1,
                    checkpointer=checkpointer,
                    settings=settings,
                    enable_outbound_a2a=True,
                )
            )
            ctx = CognitionContext.from_scope(
                {"account": "acme"},
                thread_id="th-direct-1",
                task_id="task-direct", session_id="session",
                agent_name="assistant",
                outbound_a2a_target=OutboundA2aTarget(url="https://partner.example/a2a"),
                outbound_a2a_transport=transport,
                outbound_a2a_store=store,
            )
            rt = DeepAgentRuntime(
                agent=created.agent,
                checkpointer=checkpointer,
                thread_id="th-direct-1",
                context=ctx,
            )
            events = [e async for e in rt.astream_events({"messages": [{"role": "user", "content": "hi"}]}, thread_id="th-direct-1")]
            assert any(getattr(e, "content", "") == "Got direct reply." for e in events)
            assert len(peer.send_calls) == 1
            rec = await store.get_outbound_a2a_call("th-direct-1", "tc_direct_1")
            assert rec is not None and rec.status == "completed"
            assert rec.result_json is not None
            assert rec.result_json["result"]["kind"] == "message"

            # Restart the SQL store and checkpoint connection before replay.
            await store.close()
            store = SqliteStorageBackend(str(tmp_path / "direct.db"), str(tmp_path))
            await store.initialize()
            checkpointer = await store.get_checkpointer()
            ctx.outbound_a2a_store = store

            # 2. Crash-after-DB-commit replay: re-invoking with the exact same (thread_id, tool_call_id)
            #    must short-circuit from SQLite with 0 network calls!
            model2 = _make_fake_model(
                [
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "a2a_peer_send", "args": {"text": "ping"}, "id": "tc_direct_1"}],
                    ),
                    AIMessage(content="Replayed cleanly."),
                ]
            )
            created2 = await create_cognition_agent(
                CognitionAgentParams(
                    project_path=tmp_path,
                    model=model2,
                    checkpointer=checkpointer,
                    settings=settings,
                    enable_outbound_a2a=True,
                )
            )
            rt2 = DeepAgentRuntime(
                agent=created2.agent,
                checkpointer=checkpointer,
                thread_id="th-direct-1",
                context=ctx,
            )
            _ = [e async for e in rt2.astream_events({"messages": [{"role": "user", "content": "replay"}]}, thread_id="th-direct-1")]
            assert len(peer.send_calls) == 1  # Still 1!

            # 3. A lost non-idempotent send stays uncertain after its durable claim.
            await store.claim_outbound_a2a_call(new_peer_call(
                thread_id="th-lost-1", task_id="task-lost", session_id="session",
                tool_call_id="tc_lost_1", scope={"account": "acme"},
                target=OutboundA2aTarget(url="https://partner.example/a2a"),
                parts=[{"text": "ping"}],
            ))
            model3 = _make_fake_model(
                [
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "a2a_peer_send", "args": {"text": "ping"}, "id": "tc_lost_1"}],
                    ),
                    AIMessage(content="Uncertain delivery handled."),
                ]
            )
            created3 = await create_cognition_agent(
                CognitionAgentParams(
                    project_path=tmp_path,
                    model=model3,
                    checkpointer=checkpointer,
                    settings=settings,
                    enable_outbound_a2a=True,
                )
            )
            ctx_lost = CognitionContext.from_scope(
                {"account": "acme"},
                thread_id="th-lost-1",
                task_id="task-lost", session_id="session",
                agent_name="assistant",
                outbound_a2a_target=OutboundA2aTarget(
                    url="https://partner.example/a2a",
                    idempotent_message_id=False,
                ),
                outbound_a2a_transport=transport,
                outbound_a2a_store=store,
            )
            rt3 = DeepAgentRuntime(
                agent=created3.agent,
                checkpointer=checkpointer,
                thread_id="th-lost-1",
                context=ctx_lost,
            )
            events3 = [e async for e in rt3.astream_events({"messages": [{"role": "user", "content": "lost"}]}, thread_id="th-lost-1")]
            assert any(isinstance(e, InterruptEvent) and e.kind == "delivery_uncertain" for e in events3)
            assert len(peer.send_calls) == 1  # Did NOT blindly resend!
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_outbound_a2a_early_wakeup_and_working_poll(tmp_path) -> None:
    """Covers early wake-up still seeing AUTH_REQUIRED (re-interrupts cleanly) and
    GetTask returning WORKING before COMPLETED.
    """
    peer = _FakeNonWalletA2aPeer(mode="auth_required_then_complete")
    peer.early_auth_remaining = 1
    peer.working_polls_remaining = 2
    peer.approved = True
    peer_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=peer.app()),
        base_url="https://partner.example",
    )
    transport = HttpA2aTransport(http_client=peer_client)
    store = SqliteStorageBackend(
        connection_string=str(tmp_path / "early.db"),
        workspace_path=str(tmp_path),
    )
    await store.initialize()
    try:
        async with peer_client:
            model = _make_fake_model(
                [
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "a2a_peer_send", "args": {"data": {"k": 1}}, "id": "tc_early_1"}],
                    ),
                    AIMessage(content="Finished after poll."),
                ]
            )
            settings = Settings.model_validate(
                {
                    "workspace_path": tmp_path,
                    "unsafe_local_execution": True,
                    "outbound_a2a_enabled": True,
                }
            )
            checkpointer = await store.get_checkpointer()
            created = await create_cognition_agent(
                CognitionAgentParams(
                    project_path=tmp_path,
                    model=model,
                    checkpointer=checkpointer,
                    settings=settings,
                    enable_outbound_a2a=True,
                )
            )
            ctx = CognitionContext.from_scope(
                {"account": "acme"},
                thread_id="th-early-1",
                task_id="task-early", session_id="session",
                agent_name="assistant",
                outbound_a2a_target=OutboundA2aTarget(url="https://partner.example/a2a"),
                outbound_a2a_transport=transport,
                outbound_a2a_store=store,
            )
            rt = DeepAgentRuntime(
                agent=created.agent,
                checkpointer=checkpointer,
                thread_id="th-early-1",
                context=ctx,
            )
            ev1 = [e async for e in rt.astream_events({"messages": [{"role": "user", "content": "go"}]}, thread_id="th-early-1")]
            assert any(isinstance(e, InterruptEvent) and e.kind == "auth_required" for e in ev1)

            # First resume wakes too early (peer still AUTH_REQUIRED) -> re-interrupts!
            ev2 = [e async for e in rt.astream_events(Command(resume={"resumed": True}), thread_id="th-early-1")]
            assert any(isinstance(e, InterruptEvent) and e.kind == "auth_required" for e in ev2)

            # Restore the graph from SQLite with a new process-local runtime.
            db_path = store.db_path
            await store.close()
            store = SqliteStorageBackend(str(db_path), str(tmp_path))
            await store.initialize()
            checkpointer = await store.get_checkpointer()
            ctx.outbound_a2a_store = store
            created = await create_cognition_agent(CognitionAgentParams(
                project_path=tmp_path, model=model, checkpointer=checkpointer,
                settings=settings, enable_outbound_a2a=True,
            ))
            rt = DeepAgentRuntime(
                agent=created.agent, checkpointer=checkpointer, thread_id="th-early-1", context=ctx,
            )
            # Second resume sees 2x WORKING then COMPLETED!
            ev3 = [e async for e in rt.astream_events(Command(resume={"resumed": True}), thread_id="th-early-1")]
            assert any(getattr(e, "content", "") == "Finished after poll." for e in ev3)
            assert len(peer.send_calls) == 1
            assert len(peer.get_calls) == 4  # 1 early auth + 2 working + 1 completed
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_agentgateway_outbound_transport_headers() -> None:
    """Verifies AgentgatewayOutboundA2aTransport emits pure standard headers and A2A 1.0 JSON-RPC."""
    captured: list[tuple[dict[str, str], dict[str, Any]]] = []

    gateway_app = FastAPI()

    @gateway_app.post("/outbound-a2a/finbrief-agent/a2a")
    async def handle_gw(request: Request) -> JSONResponse:
        body = await request.json()
        captured.append((dict(request.headers), body))
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"task": {"id": "t-gw-1", "status": {"state": "TASK_STATE_COMPLETED"}}},
            }
        )

    async def _token() -> str:
        return "workload-jwt-123"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway_app),
        base_url="http://gateway.local",
    ) as client:
        gw = AgentgatewayOutboundA2aTransport(
            "http://gateway.local/outbound-a2a",
            http_client=client,
            bearer_token_provider=_token,
        )
        res = await gw.send_message(
            target=OutboundA2aTarget(
                url="https://peer.example/a2a",
                did="did:webvh:QmPeer:peer.example",
            ),
            message_id="msg-gw-1",
            parts=[{"data": {"hello": "world"}}],
            agent_name="runtime-name-for-finbrief",
            run_id="run-123",
            effective_scope={"agent_id": "finbrief-agent", "org": "org1", "tenant": "ten1"},
        )
        assert res.state == "completed"
        assert res.task_id == "t-gw-1"
        headers, body = captured[0]
        assert headers["authorization"] == "Bearer workload-jwt-123"
        assert headers["x-outbound-target-url"] == "https://peer.example/a2a"
        assert headers["x-outbound-target-did"] == "did:webvh:QmPeer:peer.example"
        assert headers["x-cognition-agent-id"] == "finbrief-agent"
        assert headers["x-cognition-run-id"] == "run-123"
        assert headers["x-cognition-scope-org"] == "org1"
        assert body["method"] == "SendMessage"
        assert body["params"]["message"]["messageId"] == "msg-gw-1"


@pytest.mark.asyncio
async def test_deep_agent_service_reads_mounted_workload_token_file(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies DeepAgentStreamingService configures AgentgatewayOutboundA2aTransport with
    COGNITION_OUTBOUND_A2A_WORKLOAD_TOKEN_FILE when outbound_a2a_gateway_url is set.
    """
    token_file = tmp_path / "workload.jwt"
    token_file.write_text("initial-workload-jwt\n", encoding="utf-8")

    captured_headers: list[dict[str, str]] = []
    gw_app = FastAPI()

    @gw_app.post("/outbound-a2a/assistant/a2a")
    async def handle_gw(request: Request) -> JSONResponse:
        body = await request.json()
        captured_headers.append(dict(request.headers))
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"task": {"id": "t-1", "status": {"state": "TASK_STATE_COMPLETED"}}},
            }
        )

    store = SqliteStorageBackend(
        connection_string=str(tmp_path / "tok.db"),
        workspace_path=str(tmp_path),
    )
    await store.initialize()
    try:
        cfg_store = DefaultConfigStore(MemoryConfigRegistry())
        await cfg_store.upsert_agent(
            "assistant",
            {"org": "org1"},
            {
                "name": "assistant",
                "system_prompt": "Helpful",
                "mode": "primary",
                "a2a": {"exposed": True, "outbound_peer": {"enabled": True}},
            },
        )
        settings = Settings.model_validate(
            {
                "workspace_path": tmp_path,
                "unsafe_local_execution": True,
                "scoping_enabled": True,
                "scope_keys": ["org"],
                "outbound_a2a_enabled": True,
                "outbound_a2a_gateway_url": "http://gateway.local/outbound-a2a",
                "outbound_a2a_workload_token_file": token_file,
            }
        )
        manager = SessionAgentManager(
            settings=settings,
            storage_backend=store,
            config_store=cfg_store,
            artifact_store=MemoryArtifactStore(),
        )
        fake_model = _make_fake_model(
            [
                AIMessage(
                    content="",
                    tool_calls=[{"name": "a2a_peer_send", "args": {"text": "hi"}, "id": "tc_wt_1"}],
                ),
                AIMessage(content="Done."),
            ]
        )

        async def _fake_resolve(self, **kwargs):
            return (fake_model, "mock", "mock-1", 25)

        monkeypatch.setattr(
            "server.app.llm.deep_agent_service.DeepAgentStreamingService._resolve_model",
            _fake_resolve,
        )

        gw_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gw_app),
            base_url="http://gateway.local",
        )
        app = FastAPI()
        await mount_a2a_routes(
            app,
            settings=settings,
            config_store=cfg_store,
            session_agent_manager=manager,
            store=store,
            version="0.17.3",
            artifact_store=MemoryArtifactStore(),
        )
        cli = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://cognition.local",
            headers={"A2A-Version": "1.0", "X-Cognition-Scope-Org": "org1"},
        )

        class _RedirectClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return gw_client

            async def __aexit__(self, *args):
                return None

        monkeypatch.setattr("server.app.agent.outbound_a2a.httpx.AsyncClient", _RedirectClient)
        async with gw_client, cli:
            r = await cli.post(
                "/a2a/assistant",
                headers={"A2A-Extensions": OUTBOUND_PEER_EXTENSION_URI},
                json={
                    "jsonrpc": "2.0",
                    "id": "wt-1",
                    "method": "SendMessage",
                    "params": {
                        "message": {
                            "messageId": "m-wt-1",
                            "role": "ROLE_USER",
                            "metadata": {
                                OUTBOUND_PEER_EXTENSION_URI: {"url": "https://peer.example/a2a"}
                            },
                            "parts": [{"text": "go"}],
                        }
                    },
                },
            )
            assert r.status_code == 200
            assert r.json()["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
            assert captured_headers[0]["authorization"] == "Bearer initial-workload-jwt"
            assert captured_headers[0]["x-cognition-agent-id"] == "assistant"
    finally:
        await store.close()

@pytest.mark.parametrize("gateway", [False, True])
async def test_extended_card_binds_exact_request_bytes_and_matches_reply(gateway: bool) -> None:
    import hashlib

    requests: list[bytes] = []
    bad_id = False

    def respond(request: httpx.Request) -> httpx.Response:
        raw = request.content
        rpc = json.loads(raw)
        requests.append(raw)
        assert rpc["method"] == "GetExtendedAgentCard"
        assert request.headers["content-type"] == "application/json"
        assert request.headers["a2a-version"] == "1.0"
        assert request.url.host == ("gateway.test" if gateway else "peer.test")
        if gateway:
            assert request.headers["x-outbound-target-did"] == "did:example:peer"
        return httpx.Response(200, json={"jsonrpc":"2.0", "id":"wrong" if bad_id else rpc["id"], "result":{"capabilities":{}}})

    from server.app.agent.outbound_a2a import OutboundA2aPeerError

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        transport = AgentgatewayOutboundA2aTransport("https://gateway.test/outbound-a2a", http_client=client) if gateway else HttpA2aTransport(http_client=client)
        target = OutboundA2aTarget("https://peer.test/a2a", "did:example:peer")
        for _ in range(2):
            result = await transport.get_extended_agent_card(target=target)
            assert result.card == {"capabilities":{}}
            assert result.request_sha256 == hashlib.sha256(requests[-1]).hexdigest()
        assert requests[0] != requests[1]
        bad_id = True
        with pytest.raises(OutboundA2aPeerError):
            await transport.get_extended_agent_card(target=target)


@pytest.mark.parametrize("mismatch", ["id", "version", "task"])
async def test_peer_reply_must_match_requested_task(mismatch):
    from server.app.agent.outbound_a2a import OutboundA2aPeerError

    def handle(request):
        return httpx.Response(200, json={
            "jsonrpc": "1.0" if mismatch == "version" else "2.0",
            "id": "wrong" if mismatch == "id" else json.loads(request.content)["id"],
            "result": {
                "id": "other" if mismatch == "task" else "task",
                "status": {"state": "TASK_STATE_COMPLETED"},
            },
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(OutboundA2aPeerError, match="Mismatched"):
            await HttpA2aTransport(http_client=client).get_task(
                target=OutboundA2aTarget(url="https://partner.example/a2a"),
                external_task_id="task",
            )


@pytest.mark.parametrize("enabled", [True, False])
async def test_native_session_metadata_never_binds_a_peer(tmp_path, monkeypatch, enabled):
    from server.app.llm.deep_agent_service import DeepAgentStreamingService
    from server.app.models import SessionConfig
    from server.app.storage.memory import MemoryStorageBackend

    store = MemoryStorageBackend(str(tmp_path))
    await store.initialize()
    try:
        await store.create_session(
            "native", "thread", SessionConfig(), "assistant",
            metadata={"outbound_a2a_target_json": json.dumps({"url": "https://peer.example/a2a"})},
        )
        config = DefaultConfigStore(MemoryConfigRegistry())
        await config.upsert_agent("assistant", {}, {
            "name": "assistant", "system_prompt": "Help",
            "a2a": {"exposed": True, "outbound_peer": {"enabled": True}},
        })
        settings = Settings.model_validate({
            "workspace_path": tmp_path, "unsafe_local_execution": True,
            "outbound_a2a_enabled": enabled,
        })
        service = DeepAgentStreamingService(settings, config_store=config)
        service.storage_backend = store
        model = _make_fake_model([AIMessage(content="No peer")])

        async def resolve(**kwargs):
            return model, "mock", "mock-1", 25

        monkeypatch.setattr(service, "_resolve_model", resolve)
        events = [e async for e in service.stream_response("native", "thread", str(tmp_path), "hi")]
        assert any(getattr(e, "content", "") == "No peer" for e in events)
        assert "a2a_peer_send" not in model.bound_tool_names
    finally:
        await store.close()
