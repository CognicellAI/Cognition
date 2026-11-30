"""Graph-facing views over trusted session checkpoints and scoped Store namespaces."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Iterable, Iterator, Sequence
from copy import copy
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.store.base import (
    BaseStore,
    GetOp,
    Item,
    ListNamespacesOp,
    MatchCondition,
    Op,
    PutOp,
    Result,
    SearchOp,
)

from server.app.storage.common import effective_scope_key


class ScopedStore(BaseStore):
    def __init__(self, store: BaseStore, scope: dict[str, str]):
        self._store = store
        self._prefix = ("cognition-scope-v1", effective_scope_key(scope))

    def _translate(self, op: Op) -> Op:
        if isinstance(op, (GetOp, PutOp)):
            return op._replace(namespace=self._prefix + op.namespace)
        if isinstance(op, SearchOp):
            return op._replace(namespace_prefix=self._prefix + op.namespace_prefix)
        if isinstance(op, ListNamespacesOp):
            conditions = [MatchCondition("prefix", self._prefix)]
            for condition in op.match_conditions or ():
                if condition.match_type == "prefix":
                    condition = condition._replace(path=self._prefix + condition.path)
                conditions.append(condition)
            depth = op.max_depth + len(self._prefix) if op.max_depth is not None else None
            return op._replace(match_conditions=tuple(conditions), max_depth=depth)
        raise ValueError("Unsupported scoped Store operation")

    def _relative(self, namespace: tuple[str, ...]) -> tuple[str, ...]:
        if namespace[: len(self._prefix)] != self._prefix:
            raise ValueError("Store returned a foreign namespace")
        return namespace[len(self._prefix) :]

    def _result(self, result: Any) -> Any:
        if isinstance(result, Item):
            item = copy(result)
            item.namespace = self._relative(result.namespace)
            return item
        if isinstance(result, list):
            return [self._result(item) for item in result]
        if isinstance(result, tuple):
            return self._relative(result)
        return result

    def batch(self, ops: Iterable[Op]) -> list[Result]:
        return [self._result(r) for r in self._store.batch([self._translate(op) for op in ops])]

    async def abatch(self, ops: Iterable[Op]) -> list[Result]:
        return [
            self._result(r) for r in await self._store.abatch([self._translate(op) for op in ops])
        ]


class SessionCheckpointer(BaseCheckpointSaver):
    """The trusted owner selects the existing physical thread. Broad administration is unavailable."""

    def __init__(self, saver: BaseCheckpointSaver, thread_id: str):
        super().__init__(serde=saver.serde)
        if not thread_id:
            raise ValueError("A checkpoint owner is required")
        self._saver = saver
        self._thread = thread_id

    def _check(self, config: RunnableConfig | None) -> RunnableConfig:
        if not config or config.get("configurable", {}).get("thread_id") != self._thread:
            raise PermissionError("Checkpoint thread unavailable")
        return config

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return self._saver.get_tuple(self._check(config))

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await self._saver.aget_tuple(self._check(config))

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if before is not None:
            self._check(before)
        return self._saver.list(self._check(config), filter=filter, before=before, limit=limit)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if before is not None:
            self._check(before)
        async for record in self._saver.alist(
            self._check(config), filter=filter, before=before, limit=limit
        ):
            yield record

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return self._saver.put(self._check(config), checkpoint, metadata, new_versions)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await self._saver.aput(self._check(config), checkpoint, metadata, new_versions)

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        return self._saver.put_writes(self._check(config), writes, task_id, task_path)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        return await self._saver.aput_writes(self._check(config), writes, task_id, task_path)

    def with_allowlist(self, extra_allowlist: Collection[tuple[str, ...]]) -> SessionCheckpointer:
        return SessionCheckpointer(self._saver.with_allowlist(extra_allowlist), self._thread)

    def get_next_version(self, current: Any, channel: None) -> Any:
        return self._saver.get_next_version(current, channel)

    def delete_thread(self, thread_id: str) -> None:
        if thread_id != self._thread:
            raise PermissionError("Checkpoint thread unavailable")
        return self._saver.delete_thread(thread_id)

    async def adelete_thread(self, thread_id: str) -> None:
        if thread_id != self._thread:
            raise PermissionError("Checkpoint thread unavailable")
        return await self._saver.adelete_thread(thread_id)
