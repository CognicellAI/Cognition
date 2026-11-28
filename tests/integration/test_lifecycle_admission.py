"""Exercise lifecycle admission using independent database connections."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from uuid import uuid4

import pytest

from server.app.agent.task_runtime import AgentTaskRuntime, SubmitTask
from server.app.exceptions import RuntimeTaskConflictError
from server.app.models import RunStatus
from server.app.storage.config_registry import MemoryConfigRegistry
from server.app.storage.config_store import DefaultConfigStore
from server.app.storage.memory import MemoryStorageBackend
from server.app.storage.postgres import PostgresStorageBackend
from server.app.storage.sqlite import SqliteStorageBackend


@pytest.fixture(params=["sqlite", "postgres", "memory"])
async def clients(request, tmp_path):
    if request.param == "postgres":
        dsn = os.getenv("COGNITION_TEST_POSTGRES_DSN")
        if not dsn:
            pytest.skip("Set COGNITION_TEST_POSTGRES_DSN for PostgreSQL contract")
        stores = [PostgresStorageBackend(dsn) for _ in range(2)]
    elif request.param == "sqlite":
        stores = [SqliteStorageBackend(str(tmp_path / "state.db")) for _ in range(2)]
    else:
        stores = [MemoryStorageBackend()]
    config = DefaultConfigStore(MemoryConfigRegistry(), workspace_path=tmp_path)
    scope = {"owner": uuid4().hex}
    await config.upsert_agent("plain", scope, {"name": "plain", "system_prompt": "Hello"}, "api")
    try:
        for store in stores:
            await store.initialize()
        runtimes = [
            AgentTaskRuntime(s, default_workspace_path=str(tmp_path), config_store=config)
            for s in stores
        ]
        yield runtimes[0], runtimes[-1], scope
    finally:
        for store in stores:
            await store.close()


async def test_competing_retries_recover_one_admission(clients):
    first, second, scope = clients
    request = SubmitTask("plain", scope, "Hello", idempotency_key="first")
    a, b = await asyncio.gather(first.submit(request), second.submit(request))
    assert a.task.id == b.task.id and a.run.id == b.run.id and a.reused != b.reused
    events = await first.projection.store.list_events(
        a.session.id, run_id=a.run.id, effective_scope=scope
    )
    assert [e.event_type for e in events] == ["run.started", "message.user.accepted"]
    with pytest.raises(RuntimeTaskConflictError):
        await second.submit(replace(request, content="Changed"))
    await first.projection.transition_run(a.run, RunStatus.DONE)
    one, two = await asyncio.gather(
        *(
            runtime.submit(replace(request, context_id=a.session.id, idempotency_key=key))
            for runtime, key in ((first, "second"), (second, "third"))
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(result, RuntimeTaskConflictError) for result in (one, two)) == 1


@pytest.mark.parametrize(
    "operation",
    [
        "create_session",
        "create_task",
        "create_run",
        "update_task",
        "update_session",
        "append_event",
        "create_message",
    ],
)
async def test_fault_rolls_back_every_admission_record(clients, monkeypatch, operation):
    first, reader, scope = clients
    cls = type(first.projection.store)
    original = getattr(cls, operation)

    async def fail_after_write(self, *args, **kwargs):
        await original(self, *args, **kwargs)
        raise RuntimeError("injected write failure")

    with monkeypatch.context() as patch:
        patch.setattr(cls, operation, fail_after_write)
        with pytest.raises(RuntimeError, match="injected write failure"):
            await first.submit(
                SubmitTask(
                    "plain",
                    scope,
                    "Hello",
                    context_id="ctx-" + scope["owner"][:20],
                    idempotency_key="first",
                )
            )
    assert await reader.projection.store.list_sessions(scope) == []
    assert (
        await reader.projection.store.get_task_by_idempotency_key("plain", scope, "first") is None
    )
    retried = await reader.submit(SubmitTask("plain", scope, "Hello", idempotency_key="first"))
    assert not retried.reused


async def test_postgres_budget_survives_client_restart_and_bounds_capacity(tmp_path):
    from server.app.exceptions import RateLimitError
    from server.app.rate_limiter import RateLimitConfig, RateLimiter, budget_key

    dsn = os.getenv("COGNITION_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Set COGNITION_TEST_POSTGRES_DSN for shared budget")
    config = RateLimitConfig(requests_per_minute=1, burst_size=1, max_buckets=2)
    stores = [PostgresStorageBackend(dsn) for _ in range(2)]
    keys = [budget_key({"tenant": uuid4().hex}) for _ in range(3)]
    try:
        for store in stores:
            await store.initialize()
        a, b = [RateLimiter(config, store.debit_rate_budget) for store in stores]
        await a.check_rate_limit(keys[0])
        with pytest.raises(RateLimitError) as reject:
            await b.check_rate_limit(keys[0])
        assert 1 <= reject.value.retry_after <= 60
        await b.check_rate_limit(keys[1])
        with pytest.raises(RateLimitError):
            await a.check_rate_limit(keys[2])
        await stores[0].close()
        await stores[0].initialize()
        with pytest.raises(RateLimitError):
            await a.check_rate_limit(keys[0])
    finally:
        if stores[-1]._pool:
            await stores[-1]._pool.execute(
                "DELETE FROM rate_budgets WHERE subject=ANY($1::text[])", keys
            )
        for store in stores:
            await store.close()


async def test_recover_committed_input_and_fence_delayed_dispatch(clients):
    from server.app.agent.task_runtime import CancelTask

    owner, recovered, scope = clients
    command = SubmitTask("plain", scope, "Persist before dispatch", idempotency_key="crash")
    first = await owner.submit(command)
    retry = await recovered.submit(command)
    assert retry.reused and retry.run.metadata["dispatch_status"] == "pending"
    assert (retry.session.id, retry.task.id, retry.run.id) == (
        first.session.id,
        first.task.id,
        first.run.id,
    )
    await recovered.cancel(CancelTask(first.task.id, "plain", scope))
    assert not await owner.projection.claim_dispatch(first.run)
    next_run = await recovered.submit(
        replace(command, context_id=first.session.id, idempotency_key="fresh")
    )
    assert next_run.run.id != first.run.id
    claims = await asyncio.gather(
        owner.projection.claim_dispatch(next_run.run),
        recovered.projection.claim_dispatch(next_run.run),
    )
    assert sorted(claims) == [False, True]
