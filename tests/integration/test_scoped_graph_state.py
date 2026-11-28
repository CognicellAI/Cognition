"""Exercise graph-facing state views against the runtime's actual persistence adapters."""

import asyncio
import os
from functools import partial
from uuid import uuid4

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.store.base import GetOp, PutOp

from server.app.storage.memory import MemoryStorageBackend
from server.app.storage.postgres import PostgresStorageBackend
from server.app.storage.scoped_state import ScopedStore, SessionCheckpointer
from server.app.storage.sqlite import SqliteStorageBackend


@pytest.mark.parametrize("adapter", ["memory", "sqlite", "postgres"])
async def test_scope_views_survive_reopen_and_confine_batches(tmp_path, adapter):
    owner_id = uuid4().hex
    if adapter == "postgres":
        dsn = os.environ.get("COGNITION_TEST_POSTGRES_DSN")
        if not dsn:
            pytest.skip("Set COGNITION_TEST_POSTGRES_DSN for the PostgreSQL contract")
        factory = partial(PostgresStorageBackend, dsn)
    elif adapter == "sqlite":
        factory = partial(SqliteStorageBackend, str(tmp_path / "graph.db"))
    else:
        factory = MemoryStorageBackend
    backend = factory()
    await backend.initialize()

    async def views():
        store = await backend.get_store()
        saver = await backend.get_checkpointer()
        return [
            (
                ScopedStore(store, {"owner": owner_id, "space": label}),
                SessionCheckpointer(saver, owner_id + label),
            )
            for label in ("first", "second")
        ]

    ns = ("notes", "history")
    configs = [
        {"configurable": {"thread_id": owner_id + label, "checkpoint_ns": ""}}
        for label in ("first", "second")
    ]
    try:
        pairs = await views()
        for (store, saver), config, val in zip(pairs, configs, ("one", "two"), strict=True):
            await store.abatch([PutOp(ns, "shared", {"value": val})])
            checkpoint = empty_checkpoint()
            checkpoint["channel_values"]["name"] = val
            checkpoint["channel_versions"]["name"] = "1"
            await saver.aput(config, checkpoint, {"source": "input", "step": 0}, {"name": "1"})

        if adapter != "memory":
            await backend.close()
            backend = factory()
            await backend.initialize()
        (first, saver), (second, other) = await views()
        assert (await first.abatch([GetOp(ns, "shared")]))[0].value == {"value": "one"}
        assert (await second.aget(ns, "shared")).value == {"value": "two"}
        assert [r.namespace for r in await first.asearch(())] == [ns]
        assert await first.alist_namespaces(max_depth=1) == [("notes",)]
        assert await asyncio.to_thread(second.list_namespaces, prefix=("notes",)) == [ns]
        assert (await asyncio.to_thread(first.get, ns, "shared")).value == {"value": "one"}
        assert (await saver.aget_tuple(configs[0])).checkpoint["channel_values"]["name"] == "one"
        with pytest.raises(PermissionError):
            await saver.aget_tuple(configs[1])
        with pytest.raises(PermissionError):
            await saver.aput_writes(configs[1], [], "foreign")
        with pytest.raises(PermissionError):
            await saver.adelete_thread(configs[1]["configurable"]["thread_id"])
        with pytest.raises(PermissionError):
            list(saver.list(None))
        with pytest.raises(PermissionError):
            _ = [row async for row in saver.alist(configs[0], before=configs[1])]
        await first.adelete(ns, "shared")
        await saver.adelete_thread(configs[0]["configurable"]["thread_id"])
        assert await first.aget(ns, "shared") is None
        assert (await second.aget(ns, "shared")).value == {"value": "two"}
        assert len([row async for row in other.alist(configs[1])]) == 1
    finally:
        await backend.close()
