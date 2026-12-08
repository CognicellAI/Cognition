"""Runtime projection service for durable runs and events."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from server.app.models import (
    RunStatus,
    Session,
    SessionEvent,
    SessionRun,
    SessionStatus,
    TaskStatus,
)
from server.app.observability import (
    RUN_TRANSITION_COUNT,
    RUNTIME_EVENT_COUNT,
    add_span_event,
    current_trace_context,
    observability_context,
)
from server.app.storage.backend import StorageBackend


class ActiveRunConflictError(RuntimeError):
    """Raised when a session already has an active foreground run."""

    def __init__(self, run: SessionRun) -> None:
        self.run = run
        super().__init__(f"Session already has active run: {run.id}")


class RuntimeProjectionService:
    """Owns Cognition's durable projection of Deep Agents runtime activity."""

    def __init__(self, store: StorageBackend) -> None:
        self.store = store

    async def begin_run(
        self,
        *,
        session: Session,
        effective_scope: dict[str, str] | None = None,
        idempotency_key: str | None = None,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        task_id: str | None = None,
        parent_run_id: str | None = None,
        agent_revision: int = 1,
        runtime_manifest: dict[str, Any] | None = None,
        manifest_digest: str | None = None,
    ) -> SessionRun:
        """Create or reuse a durable active run for a session."""
        scope = session.scopes if effective_scope is None else effective_scope
        async with self.store.transaction(scope) as store:
            current_session = await store.get_session(session.id, scope)
            if current_session is None or current_session.agent_name != session.agent_name:
                raise ValueError("Session unavailable at exact scope")
            session = current_session
            projection = RuntimeProjectionService(store)
            with observability_context(
                session_id=session.id,
                thread_id=session.thread_id,
                task_id=task_id,
                scope_keys=sorted(scope),
                agent_revision=agent_revision,
                manifest_digest=manifest_digest,
            ):
                add_span_event(
                    "cognition.run.begin",
                    {
                        "session.id": session.id,
                        "cognition.thread.id": session.thread_id,
                        "cognition.scope.keys": ",".join(sorted(scope)),
                    },
                )
                span_trace_id, _span_id = current_trace_context()
                if idempotency_key:
                    existing = await store.get_run_by_idempotency_key(
                        session.id,
                        idempotency_key,
                        scope,
                    )
                    if existing is not None:
                        return existing

                active = await store.get_active_run(session.id, scope)
                if active is not None:
                    raise ActiveRunConflictError(active)

                run = await store.create_run(
                    run_id=str(uuid.uuid4()),
                    session_id=session.id,
                    thread_id=session.thread_id,
                    status=RunStatus.ACTIVE,
                    effective_scope=scope,
                    idempotency_key=idempotency_key,
                    trace_id=trace_id or span_trace_id,
                    metadata=metadata,
                    task_id=task_id,
                    parent_run_id=parent_run_id,
                    agent_revision=agent_revision,
                    runtime_manifest=runtime_manifest,
                    manifest_digest=manifest_digest,
                )
                if task_id is not None:
                    task = await store.get_task(task_id, scope)
                    if task is None:
                        raise ValueError(f"Runtime task not found for run: {task_id}")
                    linked = await store.update_task(
                        task_id,
                        scope,
                        expected_statuses={
                            TaskStatus.SUBMITTED,
                            TaskStatus.WORKING,
                            TaskStatus.INPUT_REQUIRED,
                            TaskStatus.AUTH_REQUIRED,
                        },
                        status=TaskStatus.WORKING,
                        current_run_id=run.id,
                        last_run_id=run.id,
                    )
                    if linked is None:
                        raise ActiveRunConflictError(run)
                await store.update_session(
                    session_id=session.id,
                    status=SessionStatus.ACTIVE.value,
                    metadata={
                        **session.metadata,
                        "active_run_id": run.id,
                        "latest_run_id": run.id,
                        "last_activity_at": run.last_activity_at or run.created_at,
                    },
                    effective_scope=scope,
                )
                await projection.append_event(
                    run,
                    "run.started",
                    payload={"status": RunStatus.ACTIVE.value},
                )
                return run

    async def claim_dispatch(self, run: SessionRun) -> bool:
        """Fence execution against cancellation and a competing dispatch of an admitted attempt."""
        async with self.store.transaction(run.effective_scope) as store:
            current = await store.get_run(run.id, run.effective_scope)
            if current is None or current.status != RunStatus.ACTIVE:
                return False
            state = current.metadata.get("dispatch_status")
            if state is None:
                return True  # Pre-cutover attempts use their original owner.
            if state != "pending":
                return False
            updated = await store.update_run(run.id, effective_scope=run.effective_scope,
                metadata={**current.metadata, "dispatch_status": "claimed"})
            return updated is not None

    async def append_event(
        self,
        run: SessionRun,
        event_type: str,
        *,
        payload: dict[str, Any] | None = None,
        visibility: Literal["internal", "builder", "end_user"] = "builder",
        trace_id: str | None = None,
        span_id: str | None = None,
    ) -> SessionEvent:
        """Append a durable event and advance session/run activity."""
        attributes = _runtime_attributes(
            run,
            {
                "cognition.event_type": event_type,
                "cognition.visibility": visibility,
            },
        )
        with observability_context(**_runtime_context_fields(run)):
            add_span_event("cognition.runtime_event", attributes)
            current_trace_id, current_span_id = current_trace_context()
            event_trace_id = trace_id or run.trace_id or current_trace_id
            event_span_id = span_id
            if event_span_id is None and event_trace_id == current_trace_id:
                event_span_id = current_span_id
            event = await self.store.append_event(
                event_id=str(uuid.uuid4()),
                session_id=run.session_id,
                run_id=run.id,
                event_type=event_type,
                payload=payload,
                visibility=visibility,
                effective_scope=run.effective_scope,
                trace_id=event_trace_id,
                span_id=event_span_id,
                task_id=run.task_id,
            )
            RUNTIME_EVENT_COUNT.labels(event_type=event_type, visibility=visibility).inc()
            return event

    async def transition_run(
        self,
        run: SessionRun,
        status: RunStatus,
        *,
        reason: str | None = None,
        error_code: str | None = None,
        session_status: SessionStatus | None = None,
    ) -> SessionRun:
        """Transition a run and synchronize the session summary."""
        updated, _event = await self.transition_run_with_event(
            run,
            status,
            reason=reason,
            error_code=error_code,
            session_status=session_status,
        )
        return updated

    async def transition_run_with_event(
        self,
        run: SessionRun,
        status: RunStatus,
        *,
        reason: str | None = None,
        error_code: str | None = None,
        session_status: SessionStatus | None = None,
        task_status: TaskStatus | None = None,
    ) -> tuple[SessionRun, SessionEvent]:
        """Transition a run and return the durable transition event."""
        async with self.store.transaction(run.effective_scope) as store:
            projection = RuntimeProjectionService(store)
            with observability_context(
                **_runtime_context_fields(
                    run,
                    run_status=status.value,
                    error_code=error_code,
                )
            ):
                add_span_event(
                    "cognition.run.transition",
                    _runtime_attributes(
                        run,
                        {
                            "cognition.run_status": status.value,
                            "cognition.error_code": error_code or "",
                        },
                    ),
                )
                current = await store.get_run(run.id, run.effective_scope)
                if current is None:
                    raise ValueError("Run unavailable at exact scope")
                if current.status == status or RunStatus.is_terminal(current.status):
                    # A late completion after cancellation observes the committed
                    # terminal winner, including its original durable event.
                    events = await store.list_events(
                        current.session_id, run_id=current.id, event_type=f"run.{current.status.value}",
                        effective_scope=current.effective_scope, limit=1,
                    )
                    if events:
                        return current, events[0]
                    if RunStatus.is_terminal(current.status):
                        raise ValueError("Terminal run has no matching transition event")
                if current.status != run.status:
                    raise ActiveRunConflictError(current)
                effective_status = status
                target_task_status = task_status if task_status is not None else _task_status_for_run(status)
                if run.task_id is not None and target_task_status is not None:
                    current_task = await store.get_task(run.task_id, run.effective_scope)
                    if current_task is not None and current_task.current_run_id not in {None, run.id}:
                        raise ActiveRunConflictError(current)
                    if current_task is not None and TaskStatus.is_terminal(current_task.status):
                        effective_status = _run_status_for_task(current_task.status)
                    elif current_task is not None and current_task.status != target_task_status:
                        updated_task = await store.update_task(
                            run.task_id,
                            run.effective_scope,
                            expected_statuses={current_task.status},
                            status=target_task_status,
                            current_run_id=run.id,
                            last_run_id=run.id,
                            status_reason=reason,
                        )
                        if updated_task is None:
                            winner = await store.get_task(run.task_id, run.effective_scope)
                            if winner is not None and TaskStatus.is_terminal(winner.status):
                                effective_status = _run_status_for_task(winner.status)

                updated = await store.update_run(
                    run.id,
                    status=effective_status,
                    error_code=error_code,
                    status_reason=reason,
                    effective_scope=run.effective_scope,
                )
                if updated is None:
                    raise ValueError("Run unavailable at exact scope")
                event_type = f"run.{effective_status.value}"
                event = await projection.append_event(
                    updated,
                    event_type,
                    payload={
                        "status": effective_status.value,
                        "reason": reason,
                        "error_code": error_code,
                    },
                )

                session = await store.get_session(
                    run.session_id,
                    run.effective_scope,
                )
                metadata = dict(session.metadata) if session is not None else {}
                metadata.update(
                    {
                        "latest_run_id": run.id,
                        "latest_event_type": event.event_type,
                        "last_activity_at": event.created_at,
                    }
                )
                if RunStatus.is_terminal(effective_status):
                    if metadata.get("active_run_id") == run.id:
                        metadata.pop("active_run_id", None)
                else:
                    metadata["active_run_id"] = run.id

                await store.update_session(
                    session_id=run.session_id,
                    status=(
                        session_status.value
                        if session_status
                        else _session_status_for_run(effective_status)
                    ),
                    metadata=metadata,
                    effective_scope=run.effective_scope,
                )
                RUN_TRANSITION_COUNT.labels(status=effective_status.value).inc()
                return updated, event

    async def refresh_message_count(
        self,
        session_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> int:
        """Synchronize session.message_count from the message projection."""
        messages = await self.store.list_messages_for_session(
            session_id,
            effective_scope,
        )
        count = len(messages)
        await self.store.update_message_count(session_id, count, effective_scope)
        return count

    async def rebuild_messages_from_checkpoint(
        self,
        service: Any,
        run: SessionRun,
    ) -> int | None:
        """Rebuild message projection if the runtime service supports it."""
        rebuild = getattr(service, "rebuild_message_projection", None)
        if rebuild is None:
            return None
        with observability_context(**_runtime_context_fields(run)):
            add_span_event(
                "cognition.message_projection.rebuild",
                _runtime_attributes(run, {"cognition.projection_source": "checkpoint"}),
            )
            rebuilt_count = int(
                await rebuild(
                    session_id=run.session_id,
                    thread_id=run.thread_id,
                    scope=run.effective_scope,
                )
            )
            await self.append_event(
                run,
                "message.projection.rebuilt",
                payload={"message_count": rebuilt_count, "source": "checkpoint"},
            )
            await self.store.update_message_count(
                run.session_id,
                rebuilt_count,
                run.effective_scope,
            )
            return rebuilt_count


def enrich_sse_event(event: dict[str, Any], durable_event: SessionEvent) -> dict[str, Any]:
    """Attach durable run/event correlation fields to an SSE event."""
    data = dict(event.get("data") or {})
    data["session_id"] = durable_event.session_id
    data["run_id"] = durable_event.run_id
    data["sequence"] = durable_event.sequence
    data["event_id"] = durable_event.id
    data["event_type"] = durable_event.event_type
    data["created_at"] = durable_event.created_at
    if durable_event.task_id:
        data["task_id"] = durable_event.task_id
    if durable_event.trace_id:
        data["trace_id"] = durable_event.trace_id
    return {**event, "data": data}


def _session_status_for_run(status: RunStatus) -> str:
    if status in {RunStatus.WAITING_FOR_APPROVAL, RunStatus.INTERRUPTED}:
        return SessionStatus.WAITING_FOR_APPROVAL.value
    if status == RunStatus.ABORTED:
        return SessionStatus.ABORTED.value
    if status == RunStatus.FAILED:
        return SessionStatus.FAILED.value
    if status == RunStatus.REJECTED:
        return SessionStatus.FAILED.value
    if status == RunStatus.DONE:
        return SessionStatus.IDLE.value
    if status == RunStatus.STALLED:
        return SessionStatus.STALLED.value
    if status == RunStatus.ABORTING:
        return SessionStatus.ABORTING.value
    return SessionStatus.ACTIVE.value


def _runtime_attributes(
    run: SessionRun,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "session.id": run.session_id,
        "cognition.run.id": run.id,
        "cognition.thread.id": run.thread_id,
        "cognition.scope.keys": ",".join(sorted(run.effective_scope)),
    }
    if run.trace_id:
        attributes["cognition.trace.id"] = run.trace_id
    if extra:
        attributes.update(extra)
    return attributes


def _runtime_context_fields(run: SessionRun, **extra: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "session_id": run.session_id,
        "run_id": run.id,
        "thread_id": run.thread_id,
        "task_id": run.task_id,
        "scope_keys": sorted(run.effective_scope),
        "agent_revision": run.agent_revision,
        "manifest_digest": run.manifest_digest,
    }
    fields.update(extra)
    return fields


def _task_status_for_run(status: RunStatus) -> TaskStatus | None:
    mapping = {
        RunStatus.QUEUED: TaskStatus.SUBMITTED,
        RunStatus.STARTING: TaskStatus.WORKING,
        RunStatus.ACTIVE: TaskStatus.WORKING,
        RunStatus.WAITING_FOR_APPROVAL: TaskStatus.INPUT_REQUIRED,
        RunStatus.INTERRUPTED: TaskStatus.INPUT_REQUIRED,
        RunStatus.ABORTED: TaskStatus.CANCELED,
        RunStatus.FAILED: TaskStatus.FAILED,
        RunStatus.REJECTED: TaskStatus.REJECTED,
        RunStatus.DONE: TaskStatus.COMPLETED,
    }
    return mapping.get(status)


def _run_status_for_task(status: TaskStatus) -> RunStatus:
    mapping = {
        TaskStatus.SUBMITTED: RunStatus.QUEUED,
        TaskStatus.WORKING: RunStatus.ACTIVE,
        TaskStatus.INPUT_REQUIRED: RunStatus.INTERRUPTED,
        TaskStatus.AUTH_REQUIRED: RunStatus.INTERRUPTED,
        TaskStatus.COMPLETED: RunStatus.DONE,
        TaskStatus.FAILED: RunStatus.FAILED,
        TaskStatus.CANCELED: RunStatus.ABORTED,
        TaskStatus.REJECTED: RunStatus.REJECTED,
    }
    return mapping[status]
