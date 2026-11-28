"""Two independent Python workers share only PostgreSQL and a test synchronization directory."""

import asyncio
import json
import multiprocessing
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest
from fastapi import FastAPI

from server.app.agent.task_runtime import AgentTaskRuntime, SubmitTask
from server.app.api import dependencies
from server.app.api.routes import sessions
from server.app.api.routes.messages import _observe_run_control
from server.app.exceptions import RateLimitError
from server.app.rate_limiter import RateLimitConfig, RateLimiter, budget_key
from server.app.settings import Settings
from server.app.storage.config_registry import PostgresConfigRegistry
from server.app.storage.config_store import DefaultConfigStore
from server.app.storage.postgres import PostgresStorageBackend


async def oauth_roundtrip(dsn, folder, op, args):
    import base64
    import hashlib

    from sqlalchemy.ext.asyncio import create_async_engine

    from server.app.agent.mcp_oauth_flow import McpOAuthFlowCoordinator, McpOAuthFlowError
    from server.app.storage.mcp_oauth import SqlMcpOAuthStateRepository

    server, issuer = "https://resource.test/mcp", "https://issuer.test"
    settings = Settings(
        mcp_oauth_encryption_key=args[0],
        mcp_oauth_redirect_uri="https://builder.test/callback",
        mcp_outbound_transport_enabled=True,
        mcp_allowed_origins=["https://resource.test"],
        mcp_bindings=[
            {
                "scope": {},
                "url": server,
                "auth_type": "mcp_oauth",
                "oauth_origins": [issuer, "https://resource.test"],
            }
        ],
    )

    def peer(req):
        if str(req.url) == server:
            return httpx.Response(
                401,
                headers={
                    "WWW-Authenticate": 'Bearer resource_metadata="https://resource.test/metadata"'
                },
            )
        if req.url.path == "/metadata":
            return httpx.Response(200, json={"resource": server, "authorization_servers": [issuer]})
        if ".well-known" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": issuer + "/authorize",
                    "token_endpoint": issuer + "/token",
                    "registration_endpoint": issuer + "/register",
                    "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"],
                },
            )
        if req.url.path == "/register":
            return httpx.Response(
                201,
                json={
                    "client_id": "fixture-client",
                    "redirect_uris": [settings.mcp_oauth_redirect_uri],
                },
            )
        assert str(req.url) == issuer + "/token"
        verifier = parse_qs(req.content.decode())["code_verifier"][0]
        assert (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
            == args[3]
        )
        with (folder / "exchanges").open("a") as audit:
            audit.write("exchanged\n")
        return httpx.Response(200, json={"access_token": "synthetic-token", "token_type": "Bearer"})

    repository = SqlMcpOAuthStateRepository(
        create_async_engine(dsn.replace("postgresql://", "postgresql+asyncpg://"))
    )
    coordinator = McpOAuthFlowCoordinator(
        settings=settings, repository=repository, transport=httpx.MockTransport(peer)
    )
    try:
        if op == "oauth-start":
            result = await coordinator.begin(
                agent_name="worker",
                server_alias="resource",
                server_url=server,
                effective_scope={"tenant": "one"},
            )
            params = parse_qs(urlsplit(result.authorization_url).query)
            return params["state"][0], params["code_challenge"][0]
        try:
            return (
                await coordinator.complete(
                    code="synthetic-code", state=args[1], effective_scope={"tenant": args[2]}
                )
            ).status
        except McpOAuthFlowError as exc:
            return exc.category
    finally:
        await coordinator.close()
        await repository.close()


async def a2a_roundtrip(store, folder, op):
    from tests.unit.test_a2a_jsonrpc_runtime import (
        _build_client,
        _FakeSessionAgentManager,
        _send_request,
    )

    manager = _FakeSessionAgentManager(store)
    async with await _build_client(store, folder, manager) as client:
        message = _send_request("slow-message-process")
        if op == "a2a-send":
            pending = asyncio.create_task(client.post("/a2a/researcher", json=message))
            try:
                await asyncio.wait_for(manager.service.started.wait(), 8)
                (folder / "a2a-listening").touch()
                await asyncio.wait_for(manager.service.stopped.wait(), 15)
                assert not manager.service.release.is_set()
                await asyncio.wait_for(pending, 5)
                return time.monotonic()
            finally:
                manager.service.release.set()
                await asyncio.gather(pending, return_exceptions=True)
        original = (await client.post("/a2a/researcher", json=message)).json()["result"]["task"]
        cancel = {
            "jsonrpc": "2.0",
            "id": "cancel",
            "method": "CancelTask",
            "params": {"id": original["id"]},
        }
        foreign = await client.post(
            "/a2a/researcher", json=cancel, headers={"X-Cognition-Scope-Account": "other"}
        )
        assert "error" in foreign.json()
        started = time.monotonic()
        response = (await client.post("/a2a/researcher", json=cancel)).json()
        assert response["result"]["status"]["state"] == "TASK_STATE_CANCELED"
        return started


def worker(dsn, folder, op, *args):
    return asyncio.run(operation(dsn, Path(folder), op, args))


async def operation(dsn, folder, op, args):
    store = PostgresStorageBackend(dsn)
    registry = PostgresConfigRegistry(dsn)
    config = DefaultConfigStore(registry, workspace_path=folder)
    scope = {"tenant": "scope-one"}
    try:
        await store.initialize()
        if op.startswith("a2a-"):
            return await a2a_roundtrip(store, folder, op)
        if op.startswith("oauth-"):
            return await oauth_roundtrip(dsn, folder, op, args)
        if op == "setup":
            await config.upsert_agent(
                "worker", scope, {"name": "worker", "system_prompt": "one"}, "api"
            )
            runtime = AgentTaskRuntime(
                store, config_store=config, default_workspace_path=str(folder)
            )
            execution = await runtime.submit(
                SubmitTask("worker", scope, "sample", idempotency_key="retry")
            )
            await runtime.projection.append_event(execution.run, "private", visibility="internal")
            await runtime.projection.append_event(execution.run, "public", visibility="end_user")
            return execution.session.id, execution.run.id, os.getpid()
        if op == "observe":

            async def silent():
                try:
                    (folder / "listening").touch()
                    await asyncio.wait_for(asyncio.Event().wait(), timeout=15)
                    yield None
                finally:
                    (folder / "stopped").touch()

            run = await store.get_run(args[0], scope)
            return [
                event.code
                async for event in _observe_run_control(silent(), run, store, interval=0.05)
            ]
        if op == "config":
            if args:
                await config.upsert_agent(
                    "worker", scope, {"name": "worker", "system_prompt": args[0]}, "api"
                )
            return (await config.get_agent_definition("worker", scope)).system_prompt
        if op == "budget":
            limiter = RateLimiter(
                RateLimitConfig(requests_per_minute=1, burst_size=1, max_buckets=4),
                store.debit_rate_budget,
            )
            try:
                await limiter.check_rate_limit(budget_key({"tenant": args[0]}))
                return True
            except RateLimitError as exc:
                assert exc.retry_after > 0
                return False
        app = FastAPI()
        app.include_router(sessions.router)
        app.dependency_overrides[dependencies.get_storage_backend_dep] = lambda: store
        app.dependency_overrides[dependencies.get_settings_dep] = lambda: Settings(
            scoping_enabled=True, scope_keys=["tenant"]
        )

        async def abort(*_):
            return False  # This process has no local execution handle.

        app.dependency_overrides[dependencies.get_session_agent_manager_dep] = lambda: (
            SimpleNamespace(abort_session=abort, release_sandbox_backend=lambda _: None)
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = {"x-cognition-scope-tenant": args[2] if len(args) > 2 else "scope-one"}
            if op == "abort":
                result = await client.post(f"/sessions/{args[0]}/abort", headers=headers)
            else:
                if len(args) > 3:
                    headers["Last-Event-ID"] = str(args[3])
                result = await client.get(
                    f"/sessions/{args[0]}/runs/{args[1]}/events/stream",
                    params={"visibility": "end_user"},
                    headers=headers,
                )
            return result.status_code, result.text, os.getpid()
    finally:
        await store.close()
        await registry.close()


def test_restart_abort_reconnect_config_and_budget(tmp_path):
    dsn = os.getenv("COGNITION_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Set COGNITION_TEST_POSTGRES_DSN to test independent replicas")
    database = "process_contract_" + uuid4().hex

    async def admin(sql):
        connection = await asyncpg.connect(dsn)
        try:
            await connection.execute(sql)
        finally:
            await connection.close()

    asyncio.run(admin(f'CREATE DATABASE "{database}"'))
    isolated = urlunsplit(urlsplit(dsn)._replace(path="/" + database))
    ctx = multiprocessing.get_context("spawn")
    try:
        with (
            ProcessPoolExecutor(1, mp_context=ctx) as a,
            ProcessPoolExecutor(1, mp_context=ctx) as b,
        ):

            def call(pool, op, *args):
                return pool.submit(worker, isolated, str(tmp_path), op, *args).result(timeout=25)

            session, run, first_pid = call(a, "setup")
            waiting = a.submit(worker, isolated, str(tmp_path), "observe", run)
            until = time.monotonic() + 10
            while not (tmp_path / "listening").exists() and time.monotonic() < until:
                if waiting.done():
                    waiting.result()
                time.sleep(0.05)
            assert (tmp_path / "listening").exists()
            code, _, second_pid = call(b, "abort", session)
            assert code == 200 and second_pid != first_pid
            assert waiting.result(timeout=10) == ["ABORTED"]
            assert (tmp_path / "stopped").exists()
            assert call(b, "tail", session, run, "scope-two")[0] == 404
            code, stream, _ = call(b, "tail", session, run)
            assert code == 200
            rows = [
                json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")
            ]
            assert any(row["event_type"] == "public" for row in rows)
            assert all(row["visibility"] == "end_user" for row in rows)
            assert call(a, "tail", session, run, "scope-one", rows[-1]["sequence"])[:2] == (200, "")
            assert (
                call(a, "budget", "first")
                and not call(b, "budget", "first")
                and call(b, "budget", "other")
            )
            assert call(a, "config", "two") == call(b, "config") == "two"
            send = a.submit(worker, isolated, str(tmp_path), "a2a-send")
            until = time.monotonic() + 15
            while not (tmp_path / "a2a-listening").exists() and time.monotonic() < until:
                if send.done():
                    send.result()
                time.sleep(0.05)
            assert (tmp_path / "a2a-listening").exists()
            started = call(b, "a2a-cancel")
            latency = send.result(timeout=10) - started
            print(f"A2A silent-owner cancellation observed after {latency:.3f}s")
            assert 0 <= latency < 5
            from cryptography.fernet import Fernet

            key = Fernet.generate_key().decode()
            state, challenge = call(a, "oauth-start", key)
            assert (
                call(b, "oauth-complete", key, state, "foreign", challenge)
                == "authorization_state_unknown"
            )
        with ProcessPoolExecutor(1, mp_context=ctx) as restarted:
            assert call(restarted, "config") == "two"
            assert not call(restarted, "budget", "first")
            assert call(restarted, "oauth-complete", key, state, "one", challenge) == "authorized"
            assert (
                call(restarted, "oauth-complete", key, state, "one", challenge)
                == "authorization_callback_replayed"
            )
            assert (tmp_path / "exchanges").read_text().splitlines() == ["exchanged"]
    finally:
        asyncio.run(admin(f'DROP DATABASE "{database}"'))
