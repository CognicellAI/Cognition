"""SQLite storage backend implementation.

Implements the unified StorageBackend protocol using SQLite as the
database engine. Supports sessions, messages, and checkpoint persistence.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import copy
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import aiosqlite
import structlog
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.store.base import BaseStore
from langgraph.store.sqlite.aio import AsyncSqliteStore

from server.app.exceptions import SessionAlreadyExistsError
from server.app.models import (
    Message,
    OutboundA2aCallRecord,
    RunStatus,
    RuntimeTask,
    Session,
    SessionConfig,
    SessionEvent,
    SessionRun,
    SessionStatus,
    TaskStatus,
    ToolCall,
)
from server.app.storage._checkpoint_telemetry import observe_checkpointer
from server.app.storage.backend import StorageBackend
from server.app.storage.common import (
    check_peer_claim,
    effective_scope_key,
    make_message,
    make_runtime_task,
    make_session,
    make_session_event,
    make_session_run,
    merge_session_config,
    now_utc_iso,
    peer_record,
)
from server.app.storage.message_projection import project_checkpoint_messages

logger = structlog.get_logger(__name__)


class SqliteStorageBackend:
    """SQLite-based unified storage backend.

    Implements all StorageBackend operations using a single SQLite database
    for sessions, messages, and LangGraph checkpoints.
    """

    def __init__(
        self,
        connection_string: str = ".cognition/state.db",
        workspace_path: str = ".",
    ):
        """Initialize SQLite storage backend.

        Args:
            connection_string: Path to the SQLite database file.
            workspace_path: Absolute path to the workspace directory.
        """
        self.connection_string = connection_string
        self.workspace_path = Path(workspace_path).resolve()

        # Resolve database path
        normalized_connection_string = connection_string.removeprefix("sqlite:///")
        db_path = Path(normalized_connection_string)
        if not db_path.is_absolute():
            db_path = self.workspace_path / normalized_connection_string
        self.db_path = db_path

        # Ensure directory exists
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._langgraph_resources_lock = asyncio.Lock()

        # Checkpointer state
        self._checkpointer: AsyncSqliteSaver | None = None
        self._checkpointer_context: Any | None = None

        # Store state (LangGraph cross-thread memory)
        self._store: AsyncSqliteStore | None = None
        self._store_context: Any | None = None

        logger.debug(
            "SqliteStorageBackend initialized",
            db_path=str(self.db_path),
            workspace=str(self.workspace_path),
        )

    _transaction_connection: aiosqlite.Connection | None = None

    @asynccontextmanager
    async def _connection(self, *, immediate: bool = False) -> AsyncIterator[aiosqlite.Connection]:
        if self._transaction_connection is not None:
            yield self._transaction_connection
            return
        async with aiosqlite.connect(self.db_path) as connection:
            if immediate:
                await connection.execute("BEGIN IMMEDIATE")
            yield connection
            await connection.commit()

    @asynccontextmanager
    async def transaction(self, scope: dict[str, str]) -> AsyncIterator[SqliteStorageBackend]:
        if self._transaction_connection is not None:
            yield self
            return
        async with self._connection(immediate=True) as connection:
            view = copy(self)
            view._transaction_connection = connection
            yield view

    async def initialize(self) -> None:
        """Initialize the database schema from centralized schema definitions."""
        from sqlalchemy import create_engine

        from server.app.storage.outbound_migration import upgrade_peer_calls
        from server.app.storage.schema import metadata

        # Generate DDL statements from centralized schema for SQLite dialect
        def generate_schema(connection: Any) -> None:
            # Create all tables
            metadata.create_all(connection)

        # Use sync engine to create schema in our database
        sync_engine = create_engine(f"sqlite:///{self.db_path}")
        with sync_engine.begin() as conn:
            # LangGraph uses WAL for checkpoints. Set it before concurrent runs
            # can hold read transactions and contend on the journal-mode switch.
            conn.exec_driver_sql("PRAGMA journal_mode=WAL").close()
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            metadata.create_all(conn)
            upgrade_peer_calls(conn)

        logger.info(
            "SQLite storage initialized",
            db_path=str(self.db_path),
        )

        async with self._connection() as db:
            async with db.execute("PRAGMA table_info(sessions)") as cursor:
                session_columns = {str(row[1]) async for row in cursor}
            if "metadata" not in session_columns:
                await db.execute("ALTER TABLE sessions ADD COLUMN metadata JSON DEFAULT '{}'")

            async with db.execute("PRAGMA table_info(session_runs)") as cursor:
                run_columns = {str(row[1]) async for row in cursor}
            if "task_id" not in run_columns:
                await db.execute("ALTER TABLE session_runs ADD COLUMN task_id VARCHAR(36)")

            async with db.execute("PRAGMA table_info(session_events)") as cursor:
                event_columns = {str(row[1]) async for row in cursor}
            if "task_id" not in event_columns:
                await db.execute("ALTER TABLE session_events ADD COLUMN task_id VARCHAR(36)")
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_session_runs_task "
                "ON session_runs(task_id, created_at)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_session_events_task_sequence "
                "ON session_events(task_id, sequence)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_runtime_tasks_scope_page "
                "ON runtime_tasks(agent_name, scope_key, created_at, id)"
            )

        logger.info(
            "SQLite storage initialized",
            db_path=str(self.db_path),
        )

    async def close(self) -> None:
        """Close all connections."""
        await self.close_checkpointer()
        await self.close_store()
        logger.debug("SQLite storage closed")

    # Session operations
    async def create_session(
        self,
        session_id: str,
        thread_id: str,
        config: SessionConfig,
        agent_name: str,
        title: str | None = None,
        scopes: dict[str, str] | None = None,
        metadata: dict[str, str] | None = None,
        workspace_path: str | None = None,
        idempotency_key: str | None = None,
        request_digest: str | None = None,
    ) -> Session:
        """Create a new session."""
        session = make_session(
            session_id=session_id,
            workspace_path=workspace_path or str(self.workspace_path),
            title=title,
            thread_id=thread_id,
            config=config,
            scopes=scopes,
            agent_name=agent_name,
            metadata=metadata,
        )

        config_json = json.dumps(
            {
                "provider": config.provider,
                "model": config.model,
                "temperature": config.temperature,
                "max_tokens": config.max_tokens,
                "recursion_limit": config.recursion_limit,
                "response_format": config.response_format,
                "system_prompt": config.system_prompt,
            }
        )

        scopes_json = json.dumps(scopes or {})
        metadata_json = json.dumps(metadata or {})

        try:
            async with self._connection() as db:
                await db.execute(
                    """
                    INSERT INTO sessions (
                        id, workspace_path, title, thread_id, status,
                        config, scopes, scope_key, metadata, message_count, agent_name,
                        created_at, updated_at, idempotency_key, request_digest
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session.id,
                        session.workspace_path,
                        session.title,
                        session.thread_id,
                        session.status.value,
                        config_json,
                        scopes_json,
                        effective_scope_key(scopes),
                        metadata_json,
                        session.message_count,
                        session.agent_name,
                        session.created_at,
                        session.updated_at,
                        idempotency_key,
                        request_digest,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise SessionAlreadyExistsError(session_id) from exc

        logger.info(
            "Session created",
            session_id=session_id,
            workspace=str(self.workspace_path),
        )

        return session

    async def get_session_by_idempotency_key(
        self, scope: dict[str, str], key: str
    ) -> tuple[Session, str | None] | None:
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM sessions WHERE scope_key = ? AND idempotency_key = ?",
                (effective_scope_key(scope), key),
            ) as cursor:
                row = await cursor.fetchone()
                if row is not None:
                    return self._row_to_session(row), row["request_digest"]
        return None

    async def get_session(
        self,
        session_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> Session | None:
        """Get a session only at the exact effective scope."""
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM sessions WHERE id = ? AND scope_key = ?",
                (session_id, effective_scope_key(effective_scope)),
            ) as cursor:
                row = await cursor.fetchone()
                if row and (json.loads(row["scopes"]) if row["scopes"] else {}) == (
                    effective_scope or {}
                ):
                    return self._row_to_session(row)
        return None

    async def list_sessions(
        self,
        filter_scopes: dict[str, str] | None = None,
        metadata_filters: dict[str, str] | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Session]:
        """List all sessions."""
        sessions = []
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            query = "SELECT * FROM sessions"
            exact_scope = filter_scopes or {}
            params: list[Any] = [effective_scope_key(exact_scope)]
            where_clauses: list[str] = ["scope_key = ?"]

            if metadata_filters:
                for key, value in metadata_filters.items():
                    where_clauses.append("json_extract(metadata, ?) = ?")
                    params.extend([f"$.{key}", value])

            if where_clauses:
                query += " WHERE " + " AND ".join(where_clauses)
            query += " ORDER BY updated_at DESC, id DESC"
            if limit is not None:
                query += " LIMIT ? OFFSET ?"
                params.extend([limit, offset])

            async with db.execute(query, params) as cursor:
                async for row in cursor:
                    session = self._row_to_session(row)
                    if session.scopes == exact_scope:
                        sessions.append(session)
        return sessions

    async def update_session(
        self,
        session_id: str,
        title: str | None = None,
        status: str | None = None,
        config: SessionConfig | None = None,
        agent_name: str | None = None,
        metadata: dict[str, str] | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> Session | None:
        """Update a session."""
        session = await self.get_session(session_id, effective_scope)
        if not session:
            return None

        updates = []
        params = []

        if title is not None:
            updates.append("title = ?")
            params.append(title)
            session.title = title

        if status is not None:
            updates.append("status = ?")
            params.append(status)
            session.status = SessionStatus(status)

        if agent_name is not None:
            updates.append("agent_name = ?")
            params.append(agent_name)
            session.agent_name = agent_name

        if metadata is not None:
            updates.append("metadata = ?")
            params.append(json.dumps(metadata))
            session.metadata = dict(metadata)

        if config is not None:
            new_config = merge_session_config(session.config, config)

            config_json = json.dumps(
                {
                    "provider": new_config.provider,
                    "model": new_config.model,
                    "temperature": new_config.temperature,
                    "max_tokens": new_config.max_tokens,
                    "recursion_limit": new_config.recursion_limit,
                    "response_format": new_config.response_format,
                    "system_prompt": new_config.system_prompt,
                }
            )
            updates.append("config = ?")
            params.append(config_json)
            session.config = new_config

        if not updates:
            return session

        updates.append("updated_at = ?")
        now = now_utc_iso()
        params.append(now)
        session.updated_at = now

        params.extend([session_id, effective_scope_key(effective_scope)])

        async with self._connection() as db:
            cursor = await db.execute(
                f"UPDATE sessions SET {', '.join(updates)} WHERE id = ? AND scope_key = ? AND status != 'expired'",
                params,
            )
            if cursor.rowcount == 0:
                return None

        return session

    async def update_message_count(
        self,
        session_id: str,
        count: int,
        effective_scope: dict[str, str] | None = None,
    ) -> None:
        """Update the message count for a session."""
        now = now_utc_iso()
        async with self._connection() as db:
            await db.execute(
                """
                UPDATE sessions SET message_count = ?, updated_at = ?
                WHERE id = ? AND scope_key = ? AND status != 'expired'
                """,
                (count, now, session_id, effective_scope_key(effective_scope)),
            )

    async def delete_session(
        self,
        session_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> bool:
        """Delete a session only at the exact effective scope."""
        async with self._connection() as db:
            cursor = await db.execute(
                "DELETE FROM sessions WHERE id = ? AND scope_key = ?",
                (session_id, effective_scope_key(effective_scope)),
            )
            if cursor.rowcount > 0:
                await db.execute(
                    "DELETE FROM outbound_a2a_calls WHERE session_id=? AND scope_key=?",
                    (session_id, effective_scope_key(effective_scope)),
                )
                logger.info(
                    "Session deleted",
                    session_id=session_id,
                    workspace=str(self.workspace_path),
                )
                return True
        return False

    async def scan_retention_sessions(
        self, before: str, *, after_id: str = "", limit: int = 100
    ) -> list[Session]:
        """Private bounded scan, including scopes with no current Agent definition."""
        from server.app.storage.retention import validate_retention_scan

        validate_retention_scan(before, limit)
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute(
                "SELECT * FROM sessions WHERE julianday(updated_at) <= julianday(?) AND id > ? "
                "AND status IN ('idle','done','failed','aborted','inactive','error','expired') "
                "ORDER BY id LIMIT ?", (before, after_id, limit),
            )).fetchall()
        return [self._row_to_session(row) for row in rows]

    async def claim_retention_session(
        self, session_id: str, scope: dict[str, str], before: str
    ) -> Session | None:
        """Serialize expiry with task/run admission using the SQLite write lock."""
        async with self._connection(immediate=True) as db:
            db.row_factory = aiosqlite.Row
            row = await (await db.execute(
                "UPDATE sessions SET status='expired' WHERE id=? AND scope_key=? "
                "AND julianday(updated_at)<=julianday(?) "
                "AND status IN ('idle','done','failed','aborted','inactive','error','expired') "
                "AND NOT EXISTS (SELECT 1 FROM runtime_tasks WHERE session_id=sessions.id "
                "AND (status NOT IN ('completed','failed','canceled','rejected') "
                "OR julianday(updated_at)>julianday(?))) "
                "AND NOT EXISTS (SELECT 1 FROM session_runs WHERE session_id=sessions.id "
                "AND (status NOT IN ('done','failed','aborted','rejected') OR julianday(updated_at)>julianday(?))) "
                "AND NOT EXISTS (SELECT 1 FROM messages WHERE session_id=sessions.id "
                "AND julianday(created_at)>julianday(?)) "
                "AND NOT EXISTS (SELECT 1 FROM sessions other WHERE other.thread_id=sessions.thread_id "
                "AND other.id!=sessions.id) RETURNING *",
                (session_id, effective_scope_key(scope), before, before, before, before),
            )).fetchone()
        return self._row_to_session(row) if row is not None else None

    async def purge_retention_session(self, session_id: str, scope: dict[str, str]) -> bool:
        """Delete operational rows only after a successful retention claim."""
        scope_key = effective_scope_key(scope)
        async with self._connection(immediate=True) as db:
            row = await (await db.execute(
                "SELECT id FROM sessions WHERE id=? AND scope_key=? AND status='expired'",
                (session_id, scope_key),
            )).fetchone()
            if row is None:
                return False
            for table in ("outbound_a2a_calls", "session_events", "session_runs", "runtime_tasks"):
                await db.execute(f"DELETE FROM {table} WHERE session_id=? AND scope_key=?",
                                 (session_id, scope_key))
            await db.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            await db.execute("DELETE FROM sessions WHERE id=? AND scope_key=?", (session_id, scope_key))
        return True

    @staticmethod
    async def _assert_session_writable(db: Any, session_id: str, scope: dict[str, str] | None) -> None:
        row = await (await db.execute(
            "SELECT status FROM sessions WHERE id=? AND scope_key=?",
            (session_id, effective_scope_key(scope)),
        )).fetchone()
        if row is None or row[0] == "expired":
            raise ValueError("Session is unavailable for new work")

    # Message operations
    async def create_message(
        self,
        message_id: str,
        session_id: str,
        role: Literal["user", "assistant", "system", "tool"],
        content: str | None,
        parent_id: str | None = None,
        tool_calls: list[ToolCall] | None = None,
        tool_call_id: str | None = None,
        token_count: int | None = None,
        model_used: str | None = None,
        metadata: dict[str, Any] | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> Message:
        """Create a new message."""
        if await self.get_session(session_id, effective_scope) is None:
            raise ValueError("Session not found at exact message scope")
        message = make_message(
            message_id=message_id,
            session_id=session_id,
            role=role,
            content=content,
            parent_id=parent_id,
            tool_calls=tool_calls,
            tool_call_id=tool_call_id,
            token_count=token_count,
            model_used=model_used,
            metadata=metadata,
        )
        now = message.created_at.isoformat()

        async with self._connection(immediate=True) as db:
            await self._assert_session_writable(db, session_id, effective_scope)
            await db.execute(
                """
                INSERT INTO messages (id, session_id, role, content, parent_id, created_at, tool_calls, tool_call_id, token_count, model_used, metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message.id,
                    message.session_id,
                    message.role,
                    message.content,
                    message.parent_id,
                    now,
                    json.dumps(
                        [{"name": tc.name, "args": tc.args, "id": tc.id} for tc in tool_calls]
                    )
                    if tool_calls
                    else None,
                    message.tool_call_id,
                    message.token_count,
                    message.model_used,
                    json.dumps(metadata) if metadata else None,
                ),
            )

        logger.debug(
            "Message created",
            message_id=message_id,
            session_id=session_id,
        )

        return message

    async def get_message(
        self,
        message_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> Message | None:
        """Get a message after an exact-scoped session join."""
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT messages.* FROM messages
                JOIN sessions ON sessions.id = messages.session_id
                WHERE messages.id = ? AND sessions.scope_key = ?
                """,
                (message_id, effective_scope_key(effective_scope)),
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return self._row_to_message(row)
        return None

    async def get_messages_by_session(
        self,
        session_id: str,
        limit: int = 50,
        offset: int = 0,
        effective_scope: dict[str, str] | None = None,
    ) -> tuple[list[Message], int]:
        """Get messages for a session with pagination."""
        messages: list[Message] = []
        if await self.get_session(session_id, effective_scope) is None:
            return [], 0

        async with self._connection() as db:
            db.row_factory = aiosqlite.Row

            # Get total count
            async with db.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ?",
                (session_id,),
            ) as cursor:
                row = await cursor.fetchone()
                total = row[0] if row else 0

            # Get paginated messages
            # Handle limit=-1 (no limit) by using total count
            query_limit = total if limit < 0 else limit
            async with db.execute(
                """
                SELECT * FROM messages 
                WHERE session_id = ?
                ORDER BY created_at ASC
                LIMIT ? OFFSET ?
                """,
                (session_id, query_limit, offset),
            ) as cursor:
                async for row in cursor:
                    messages.append(self._row_to_message(row))

        return messages, total

    async def list_messages_for_session(
        self,
        session_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> list[Message]:
        """List all messages for a session."""
        messages: list[Message] = []
        if await self.get_session(session_id, effective_scope) is None:
            return messages
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT * FROM messages 
                WHERE session_id = ?
                ORDER BY created_at ASC
                """,
                (session_id,),
            ) as cursor:
                async for row in cursor:
                    messages.append(self._row_to_message(row))
        return messages

    async def rebuild_message_projection(
        self,
        session_id: str,
        thread_id: str,
        checkpoint_messages: list[Any],
        effective_scope: dict[str, str] | None = None,
    ) -> int:
        """Rebuild API message projection from authoritative checkpoint messages."""
        del thread_id
        if await self.get_session(session_id, effective_scope) is None:
            return 0

        projected_messages = project_checkpoint_messages(session_id, checkpoint_messages)

        async with self._connection(immediate=True) as db:
            try:
                await self._assert_session_writable(db, session_id, effective_scope)
            except ValueError:
                return 0
            await db.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            for message in projected_messages:
                await db.execute(
                    """
                    INSERT INTO messages (id, session_id, role, content, parent_id, created_at, tool_calls, tool_call_id, token_count, model_used, metadata)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message.id,
                        message.session_id,
                        message.role,
                        message.content,
                        message.parent_id,
                        message.created_at.isoformat(),
                        json.dumps(
                            [
                                {"name": tc.name, "args": tc.args, "id": tc.id}
                                for tc in message.tool_calls
                            ]
                        )
                        if message.tool_calls
                        else None,
                        message.tool_call_id,
                        message.token_count,
                        message.model_used,
                        json.dumps(message.metadata) if message.metadata else None,
                    ),
                )

            now = now_utc_iso()
            await db.execute(
                """
                UPDATE sessions SET message_count = ?, updated_at = ?
                WHERE id = ? AND scope_key = ?
                """,
                (
                    len(projected_messages),
                    now,
                    session_id,
                    effective_scope_key(effective_scope),
                ),
            )

        return len(projected_messages)

    async def delete_messages_for_session(
        self,
        session_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> int:
        """Delete all messages for a session."""
        if await self.get_session(session_id, effective_scope) is None:
            return 0
        async with self._connection() as db:
            cursor = await db.execute(
                "DELETE FROM messages WHERE session_id = ?",
                (session_id,),
            )
            deleted = int(cursor.rowcount)

            if deleted > 0:
                logger.info(
                    "Messages deleted for session",
                    session_id=session_id,
                    count=deleted,
                )
            return deleted

    # Runtime operations
    async def create_task(
        self,
        task_id: str,
        context_id: str,
        session_id: str,
        agent_name: str,
        effective_scope: dict[str, str],
        status: TaskStatus = TaskStatus.SUBMITTED,
        idempotency_key: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> RuntimeTask:
        """Create a durable task with exact scope ownership."""
        task = make_runtime_task(
            task_id=task_id,
            context_id=context_id,
            session_id=session_id,
            agent_name=agent_name,
            status=status,
            effective_scope=effective_scope,
            idempotency_key=idempotency_key,
            metadata=metadata,
        )
        async with self._connection(immediate=True) as db:
            await self._assert_session_writable(db, session_id, effective_scope)
            await db.execute(
                """
                INSERT INTO runtime_tasks (
                    id, context_id, session_id, agent_name, status,
                    effective_scope, scope_key, current_run_id, last_run_id,
                    idempotency_key, status_reason, metadata, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.id,
                    task.context_id,
                    task.session_id,
                    task.agent_name,
                    task.status.value,
                    json.dumps(task.effective_scope, sort_keys=True),
                    effective_scope_key(task.effective_scope),
                    task.current_run_id,
                    task.last_run_id,
                    task.idempotency_key,
                    task.status_reason,
                    json.dumps(task.metadata),
                    task.created_at,
                    task.updated_at,
                ),
            )
        return task

    async def get_task(
        self,
        task_id: str,
        effective_scope: dict[str, str],
        agent_name: str | None = None,
    ) -> RuntimeTask | None:
        """Get a task only for its exact scope and optional agent."""
        query = "SELECT * FROM runtime_tasks WHERE id = ? AND scope_key = ?"
        params: list[Any] = [task_id, effective_scope_key(effective_scope)]
        if agent_name is not None:
            query += " AND agent_name = ?"
            params.append(agent_name)
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(query, params) as cursor:
                row = await cursor.fetchone()
        if row is None:
            return None
        task = self._row_to_task(row)
        return task if task.effective_scope == effective_scope else None

    async def get_task_by_idempotency_key(
        self,
        agent_name: str,
        effective_scope: dict[str, str],
        idempotency_key: str,
    ) -> RuntimeTask | None:
        """Get a task by its exact agent/scope idempotency namespace."""
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT * FROM runtime_tasks
                WHERE agent_name = ? AND scope_key = ? AND idempotency_key = ?
                LIMIT 1
                """,
                (agent_name, effective_scope_key(effective_scope), idempotency_key),
            ) as cursor:
                row = await cursor.fetchone()
        if row is None:
            return None
        task = self._row_to_task(row)
        return task if task.effective_scope == effective_scope else None

    async def list_tasks(
        self,
        agent_name: str,
        effective_scope: dict[str, str],
        context_id: str | None = None,
        statuses: set[TaskStatus] | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> tuple[list[RuntimeTask], str | None]:
        """List tasks for an exact agent/scope with stable cursor pagination."""
        query = "SELECT * FROM runtime_tasks WHERE agent_name = ? AND scope_key = ?"
        params: list[Any] = [agent_name, effective_scope_key(effective_scope)]
        if context_id is not None:
            query += " AND context_id = ?"
            params.append(context_id)
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            query += f" AND status IN ({placeholders})"
            params.extend(status.value for status in sorted(statuses, key=str))
        if cursor is not None:
            query += (
                " AND (created_at, id) < (SELECT created_at, id FROM runtime_tasks WHERE id = ?)"
            )
            params.append(cursor)
        page_size = max(1, min(limit, 1000))
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(page_size + 1)
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(query, params) as db_cursor:
                rows = await db_cursor.fetchall()
        tasks = [self._row_to_task(row) for row in rows]
        tasks = [task for task in tasks if task.effective_scope == effective_scope]
        has_more = len(tasks) > page_size
        page = tasks[:page_size]
        return page, page[-1].id if page and has_more else None

    async def update_task(
        self,
        task_id: str,
        effective_scope: dict[str, str],
        expected_statuses: set[TaskStatus] | None = None,
        status: TaskStatus | None = None,
        current_run_id: str | None = None,
        last_run_id: str | None = None,
        status_reason: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> RuntimeTask | None:
        """Conditionally update a task while preserving terminal immutability."""
        current = await self.get_task(task_id, effective_scope)
        if current is None or (
            expected_statuses is not None and current.status not in expected_statuses
        ):
            return None
        if status is not None and not TaskStatus.can_transition(current.status, status):
            return None
        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status.value)
        if current_run_id is not None:
            updates.append("current_run_id = ?")
            params.append(current_run_id)
        if last_run_id is not None:
            updates.append("last_run_id = ?")
            params.append(last_run_id)
        if status_reason is not None:
            updates.append("status_reason = ?")
            params.append(status_reason)
        if metadata is not None:
            updates.append("metadata = ?")
            params.append(json.dumps(metadata))
        if not updates:
            return current
        updates.append("updated_at = ?")
        params.append(now_utc_iso())
        params.extend([task_id, effective_scope_key(effective_scope), current.status.value])
        async with self._connection() as db:
            cursor_result = await db.execute(
                f"""
                UPDATE runtime_tasks SET {", ".join(updates)}
                WHERE id = ? AND scope_key = ? AND status = ?
                """,
                params,
            )
        if cursor_result.rowcount != 1:
            return None
        return await self.get_task(task_id, effective_scope)

    async def delete_task_data(self, task_id: str, effective_scope: dict[str, str]) -> bool:
        """Delete only terminal, exact-scope data owned by one task."""
        current = await self.get_task(task_id, effective_scope)
        if current is None or not TaskStatus.is_terminal(current.status):
            return False
        scope_key = effective_scope_key(effective_scope)
        async with self._connection() as db:
            await db.execute(
                "DELETE FROM outbound_a2a_calls WHERE task_id=? AND scope_key=?",
                (task_id, scope_key),
            )
            await db.execute(
                "DELETE FROM session_events WHERE task_id = ? AND scope_key = ?",
                (task_id, scope_key),
            )
            await db.execute(
                "DELETE FROM messages WHERE json_extract(metadata, '$.task_id') = ?",
                (task_id,),
            )
            await db.execute(
                "DELETE FROM session_runs WHERE task_id = ? AND scope_key = ?",
                (task_id, scope_key),
            )
            cursor = await db.execute(
                "DELETE FROM runtime_tasks WHERE id = ? AND scope_key = ?",
                (task_id, scope_key),
            )
        return bool(cursor.rowcount == 1)

    async def create_run(
        self,
        run_id: str,
        session_id: str,
        thread_id: str,
        status: RunStatus = RunStatus.QUEUED,
        effective_scope: dict[str, str] | None = None,
        idempotency_key: str | None = None,
        parent_run_id: str | None = None,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        task_id: str | None = None,
        agent_revision: int = 1,
        runtime_manifest: dict[str, Any] | None = None,
        manifest_digest: str | None = None,
    ) -> SessionRun:
        """Create a durable run for a session."""
        exact_scope = effective_scope or {}
        if await self.get_session(session_id, exact_scope) is None:
            raise ValueError("Session not found at exact run scope")
        runs = await self.list_runs(session_id, exact_scope)
        now = now_utc_iso()
        run = make_session_run(
            run_id=run_id,
            session_id=session_id,
            thread_id=thread_id,
            status=status,
            effective_scope=effective_scope,
            agent_revision=agent_revision,
            runtime_manifest=runtime_manifest,
            manifest_digest=manifest_digest,
            attempt=len(runs) + 1,
            idempotency_key=idempotency_key,
            parent_run_id=parent_run_id,
            trace_id=trace_id,
            metadata=metadata,
            started_at=now if status in {RunStatus.STARTING, RunStatus.ACTIVE} else None,
            last_activity_at=now,
            task_id=task_id,
        )
        async with self._connection(immediate=True) as db:
            await self._assert_session_writable(db, session_id, effective_scope)
            await db.execute(
                """
                INSERT INTO session_runs (
                    id, session_id, thread_id, task_id, status, effective_scope,
                    scope_key, agent_revision, runtime_manifest, manifest_digest,
                    idempotency_key, attempt, parent_run_id, started_at,
                    last_activity_at, completed_at, error_code, status_reason,
                    trace_id, metadata, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    run.session_id,
                    run.thread_id,
                    run.task_id,
                    run.status.value,
                    json.dumps(run.effective_scope),
                    effective_scope_key(run.effective_scope),
                    run.agent_revision,
                    json.dumps(run.runtime_manifest),
                    run.manifest_digest,
                    run.idempotency_key,
                    run.attempt,
                    run.parent_run_id,
                    run.started_at,
                    run.last_activity_at,
                    run.completed_at,
                    run.error_code,
                    run.status_reason,
                    run.trace_id,
                    json.dumps(run.metadata),
                    run.created_at,
                    run.updated_at,
                ),
            )
        return run

    async def get_run(
        self,
        run_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> SessionRun | None:
        """Get a run by ID only at the exact scope."""
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM session_runs WHERE id = ? AND scope_key = ?",
                (run_id, effective_scope_key(effective_scope)),
            ) as cursor:
                row = await cursor.fetchone()
                if row and (
                    json.loads(row["effective_scope"]) if row["effective_scope"] else {}
                ) == (effective_scope or {}):
                    return self._row_to_run(row)
        return None

    async def get_run_by_idempotency_key(
        self,
        session_id: str,
        idempotency_key: str,
        effective_scope: dict[str, str] | None = None,
    ) -> SessionRun | None:
        """Get an existing run by session and idempotency key."""
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT * FROM session_runs
                WHERE session_id = ? AND idempotency_key = ? AND scope_key = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (session_id, idempotency_key, effective_scope_key(effective_scope)),
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return self._row_to_run(row)
        return None

    async def list_runs(
        self,
        session_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> list[SessionRun]:
        """List runs for a session, newest first."""
        runs = []
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT * FROM session_runs
                WHERE session_id = ? AND scope_key = ?
                ORDER BY created_at DESC
                """,
                (session_id, effective_scope_key(effective_scope)),
            ) as cursor:
                async for row in cursor:
                    runs.append(self._row_to_run(row))
        return runs

    async def get_active_run(
        self,
        session_id: str,
        effective_scope: dict[str, str] | None = None,
    ) -> SessionRun | None:
        """Get the active foreground run for a session."""
        active_statuses = (
            RunStatus.QUEUED.value,
            RunStatus.STARTING.value,
            RunStatus.ACTIVE.value,
            RunStatus.WAITING_FOR_APPROVAL.value,
            RunStatus.STALLED.value,
            RunStatus.ABORTING.value,
        )
        placeholders = ", ".join("?" for _ in active_statuses)
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                f"""
                SELECT * FROM session_runs
                WHERE session_id = ? AND scope_key = ? AND status IN ({placeholders})
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (session_id, effective_scope_key(effective_scope), *active_statuses),
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return self._row_to_run(row)
        return None

    async def update_run(
        self,
        run_id: str,
        status: RunStatus | str | None = None,
        last_activity_at: str | None = None,
        completed_at: str | None = None,
        error_code: str | None = None,
        status_reason: str | None = None,
        metadata: dict[str, Any] | None = None,
        trace_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> SessionRun | None:
        """Update durable run state."""
        run = await self.get_run(run_id, effective_scope)
        if run is None:
            return None

        updates: list[str] = []
        params: list[Any] = []
        now = now_utc_iso()
        if status is not None:
            run_status = status if isinstance(status, RunStatus) else RunStatus(status)
            updates.append("status = ?")
            params.append(run_status.value)
            if run.started_at is None and run_status in {RunStatus.STARTING, RunStatus.ACTIVE}:
                updates.append("started_at = ?")
                params.append(now)
            if RunStatus.is_terminal(run_status) and completed_at is None:
                completed_at = now
        if last_activity_at is not None:
            updates.append("last_activity_at = ?")
            params.append(last_activity_at)
        if completed_at is not None:
            updates.append("completed_at = ?")
            params.append(completed_at)
        if error_code is not None:
            updates.append("error_code = ?")
            params.append(error_code)
        if status_reason is not None:
            updates.append("status_reason = ?")
            params.append(status_reason)
        if metadata is not None:
            updates.append("metadata = ?")
            params.append(json.dumps(metadata))
        if trace_id is not None:
            updates.append("trace_id = ?")
            params.append(trace_id)
        if not updates:
            return run
        updates.append("updated_at = ?")
        params.append(now)
        params.extend([run_id, effective_scope_key(effective_scope)])
        async with self._connection(immediate=True) as db:
            try:
                await self._assert_session_writable(db, run.session_id, effective_scope)
            except ValueError:
                return None
            await db.execute(
                f"UPDATE session_runs SET {', '.join(updates)} WHERE id = ? AND scope_key = ?",
                params,
            )
        return await self.get_run(run_id, effective_scope)

    async def append_event(
        self,
        event_id: str,
        session_id: str,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        visibility: Literal["internal", "builder", "end_user"] = "builder",
        effective_scope: dict[str, str] | None = None,
        trace_id: str | None = None,
        span_id: str | None = None,
        task_id: str | None = None,
    ) -> SessionEvent:
        """Append a durable runtime event."""
        if task_id is None:
            run = await self.get_run(run_id, effective_scope)
            task_id = run.task_id if run is not None else None
        if await self.get_run(run_id, effective_scope) is None:
            raise ValueError("Run not found at exact event scope")
        async with self._connection(immediate=True) as db:
            await self._assert_session_writable(db, session_id, effective_scope)
            async with db.execute(
                """
                SELECT COALESCE(MAX(sequence), 0) + 1 FROM session_events
                WHERE session_id = ? AND scope_key = ?
                """,
                (session_id, effective_scope_key(effective_scope)),
            ) as cursor:
                row = await cursor.fetchone()
                sequence = int(row[0]) if row else 1
            event = make_session_event(
                event_id=event_id,
                session_id=session_id,
                run_id=run_id,
                sequence=sequence,
                event_type=event_type,
                visibility=visibility,
                payload=payload,
                effective_scope=effective_scope,
                trace_id=trace_id,
                span_id=span_id,
                task_id=task_id,
            )
            await db.execute(
                """
                INSERT INTO session_events (
                    id, session_id, run_id, task_id, sequence, event_type, visibility,
                    payload, effective_scope, scope_key, trace_id, span_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    event.session_id,
                    event.run_id,
                    event.task_id,
                    event.sequence,
                    event.event_type,
                    event.visibility,
                    json.dumps(event.payload),
                    json.dumps(event.effective_scope),
                    effective_scope_key(event.effective_scope),
                    event.trace_id,
                    event.span_id,
                    event.created_at,
                ),
            )
            metadata_patch = {
                "latest_run_id": run_id,
                "latest_event_type": event_type,
                "last_activity_at": event.created_at,
            }
            session = await self.get_session(session_id, effective_scope)
            if session is not None:
                metadata = {**session.metadata, **metadata_patch}
                await db.execute(
                    """
                    UPDATE sessions SET metadata = ?, updated_at = ?
                    WHERE id = ? AND scope_key = ?
                    """,
                    (
                        json.dumps(metadata),
                        event.created_at,
                        session_id,
                        effective_scope_key(effective_scope),
                    ),
                )
            await db.execute(
                """
                UPDATE session_runs SET last_activity_at = ?, updated_at = ?
                WHERE id = ? AND scope_key = ?
                """,
                (
                    event.created_at,
                    event.created_at,
                    run_id,
                    effective_scope_key(effective_scope),
                ),
            )
        return event

    async def list_events(
        self,
        session_id: str,
        run_id: str | None = None,
        after_sequence: int | None = None,
        limit: int = 100,
        visibility: Literal["internal", "builder", "end_user"] | None = None,
        event_type: str | None = None,
        task_id: str | None = None,
        effective_scope: dict[str, str] | None = None,
    ) -> list[SessionEvent]:
        """List runtime events for a session using cursor-style filters."""
        query = "SELECT * FROM session_events WHERE session_id = ? AND scope_key = ?"
        params: list[Any] = [session_id, effective_scope_key(effective_scope)]
        if run_id is not None:
            query += " AND run_id = ?"
            params.append(run_id)
        if after_sequence is not None:
            query += " AND sequence > ?"
            params.append(after_sequence)
        if visibility is not None:
            query += " AND visibility = ?"
            params.append(visibility)
        if event_type is not None:
            query += " AND event_type = ?"
            params.append(event_type)
        if task_id is not None:
            query += " AND task_id = ?"
            params.append(task_id)
        query += " ORDER BY sequence ASC LIMIT ?"
        params.append(limit)

        events = []
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(query, params) as cursor:
                async for row in cursor:
                    events.append(self._row_to_event(row))
        return events

    # Checkpointer operations
    async def get_checkpointer(self) -> BaseCheckpointSaver:
        """Get the SQLite checkpointer."""
        async with self._langgraph_resources_lock:
            if self._checkpointer:
                return self._checkpointer

            self._checkpointer_context = AsyncSqliteSaver.from_conn_string(str(self.db_path))
            self._checkpointer = observe_checkpointer(await self._checkpointer_context.__aenter__())

            return self._checkpointer

    async def close_checkpointer(self) -> None:
        """Close the checkpointer connection."""
        async with self._langgraph_resources_lock:
            if self._checkpointer_context:
                await self._checkpointer_context.__aexit__(None, None, None)
                self._checkpointer_context = None
                self._checkpointer = None

    async def get_store(self) -> BaseStore | None:
        """Get the SQLite store for cross-thread agent memory."""
        async with self._langgraph_resources_lock:
            if self._store:
                return self._store

            self._store_context = AsyncSqliteStore.from_conn_string(str(self.db_path))
            self._store = await self._store_context.__aenter__()
            return self._store

    async def close_store(self) -> None:
        """Close the store connection."""
        async with self._langgraph_resources_lock:
            if self._store_context:
                await self._store_context.__aexit__(None, None, None)
                self._store_context = None
                self._store = None

    async def claim_outbound_a2a_call(
        self, call: OutboundA2aCallRecord
    ) -> tuple[OutboundA2aCallRecord, bool]:
        """Claim once, returning the existing operation on a retry."""
        now = now_utc_iso()
        async with self._connection(immediate=True) as db:
            db.row_factory = aiosqlite.Row
            legacy = await (await db.execute(
                """SELECT 1 FROM outbound_a2a_calls WHERE thread_id=? AND tool_call_id=? AND task_id IS NULL""",
                (call.thread_id, call.tool_call_id,),
            )).fetchone()
            if legacy is not None:
                raise ValueError("Legacy outbound call requires reconciliation")
            inserted = await (await db.execute(
                """INSERT INTO outbound_a2a_calls (
                    thread_id, operation_id, tool_call_id, task_id, session_id, scope_key,
                    target_digest, request_digest, message_id, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'delivery_uncertain', ?, ?)
                ON CONFLICT (thread_id, operation_id) DO NOTHING RETURNING *""",
                (call.thread_id, call.operation_id, call.tool_call_id, call.task_id,
                call.session_id, call.scope_key, call.target_digest, call.request_digest,
                call.message_id, now, now,),
            )).fetchone()
            if inserted is not None:
                return peer_record(inserted), True
            row = await (await db.execute(
                """SELECT * FROM outbound_a2a_calls WHERE thread_id=? AND operation_id=?""",
                (call.thread_id, call.operation_id,),
            )).fetchone()
            if row is None:
                raise ValueError("Outbound operation unavailable")
            existing = peer_record(row)
            check_peer_claim(existing, call)
            return existing, False

    async def get_outbound_a2a_call(
        self, thread_id: str, tool_call_id: str, *, task_id: str | None = None
    ) -> OutboundA2aCallRecord | None:
        """Inspect the call only when its owner is unambiguous."""
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute(
                """SELECT * FROM outbound_a2a_calls WHERE thread_id=? AND tool_call_id=?
                AND (CAST(? AS TEXT) IS NULL OR task_id=?) LIMIT 2""",
                (thread_id, tool_call_id, task_id, task_id,),
            )).fetchall()
        matches = list(rows)
        return peer_record(matches[0]) if len(matches) == 1 else None

    async def update_outbound_a2a_call(
        self, call: OutboundA2aCallRecord
    ) -> OutboundA2aCallRecord:
        """Advance a call only from the observed version."""
        async with self._connection() as db:
            db.row_factory = aiosqlite.Row
            row = await (await db.execute(
                """UPDATE outbound_a2a_calls SET status=?, external_task_id=?, external_context_id=?,
                result_json=?, resume_count=?, updated_at=?, version=version+1
                WHERE thread_id=? AND operation_id=? AND version=?
                AND task_id=? AND session_id=? AND scope_key=? AND tool_call_id=?
                AND target_digest=? AND request_digest=? RETURNING *""",
                (call.status, call.external_task_id, call.external_context_id,
                json.dumps(call.result_json) if call.result_json is not None else None,
                call.resume_count, now_utc_iso(), call.thread_id, call.operation_id, call.version,
                call.task_id, call.session_id, call.scope_key, call.tool_call_id,
                call.target_digest, call.request_digest),
            )).fetchone()
        if row is None:
            raise ValueError("Stale outbound operation")
        return peer_record(row)

    # Health check
    async def health_check(self) -> dict[str, Any]:
        """Check backend health status."""
        try:
            async with self._connection() as db:
                await db.execute("SELECT 1")
            return {
                "status": "healthy",
                "backend": "sqlite",
                "path": str(self.db_path),
            }
        except Exception as e:
            return {
                "status": "unhealthy",
                "backend": "sqlite",
                "path": str(self.db_path),
                "error": str(e),
            }

    # Helper methods
    def _row_to_session(self, row: aiosqlite.Row) -> Session:
        """Convert a database row to a Session."""
        config_data = json.loads(row["config"])
        scopes_data = json.loads(row["scopes"]) if row["scopes"] else {}
        return Session(
            id=row["id"],
            workspace_path=row["workspace_path"],
            title=row["title"],
            thread_id=row["thread_id"],
            status=SessionStatus(row["status"]),
            config=SessionConfig(
                provider=config_data.get("provider"),
                model=config_data.get("model"),
                temperature=config_data.get("temperature"),
                max_tokens=config_data.get("max_tokens"),
                recursion_limit=config_data.get("recursion_limit"),
                response_format=config_data.get("response_format"),
                system_prompt=config_data.get("system_prompt"),
            ),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            message_count=row["message_count"],
            agent_name=row["agent_name"],
            scopes=scopes_data,
            metadata=json.loads(row["metadata"]) if row["metadata"] else {},
        )

    def _row_to_message(self, row: aiosqlite.Row) -> Message:
        """Convert a database row to a Message."""
        tool_calls_data = row["tool_calls"]
        tool_calls = None
        if tool_calls_data:
            try:
                tc_list = json.loads(tool_calls_data)
                tool_calls = [
                    ToolCall(name=tc["name"], args=tc.get("args", {}), id=tc["id"])
                    for tc in tc_list
                ]
            except (json.JSONDecodeError, KeyError, TypeError):
                tool_calls = None

        metadata_data = row["metadata"]
        metadata = None
        if metadata_data:
            try:
                metadata = json.loads(metadata_data)
            except json.JSONDecodeError:
                metadata = None

        return make_message(
            message_id=row["id"],
            session_id=row["session_id"],
            role=row["role"],
            content=row["content"],
            parent_id=row["parent_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            tool_calls=tool_calls,
            tool_call_id=row["tool_call_id"],
            token_count=row["token_count"],
            model_used=row["model_used"],
            metadata=metadata,
        )

    def _row_to_run(self, row: aiosqlite.Row) -> SessionRun:
        """Convert a database row to a SessionRun."""
        return make_session_run(
            run_id=row["id"],
            session_id=row["session_id"],
            thread_id=row["thread_id"],
            status=RunStatus(row["status"]),
            effective_scope=json.loads(row["effective_scope"]) if row["effective_scope"] else {},
            agent_revision=int(row["agent_revision"]),
            runtime_manifest=(
                json.loads(row["runtime_manifest"]) if row["runtime_manifest"] else {}
            ),
            manifest_digest=row["manifest_digest"],
            attempt=row["attempt"],
            idempotency_key=row["idempotency_key"],
            parent_run_id=row["parent_run_id"],
            started_at=row["started_at"],
            last_activity_at=row["last_activity_at"],
            completed_at=row["completed_at"],
            error_code=row["error_code"],
            status_reason=row["status_reason"],
            trace_id=row["trace_id"],
            metadata=json.loads(row["metadata"]) if row["metadata"] else {},
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            task_id=row["task_id"],
        )

    def _row_to_task(self, row: aiosqlite.Row) -> RuntimeTask:
        """Convert a database row to a RuntimeTask."""
        return make_runtime_task(
            task_id=row["id"],
            context_id=row["context_id"],
            session_id=row["session_id"],
            agent_name=row["agent_name"],
            status=TaskStatus(row["status"]),
            effective_scope=json.loads(row["effective_scope"]),
            current_run_id=row["current_run_id"],
            last_run_id=row["last_run_id"],
            idempotency_key=row["idempotency_key"],
            status_reason=row["status_reason"],
            metadata=json.loads(row["metadata"]) if row["metadata"] else {},
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_event(self, row: aiosqlite.Row) -> SessionEvent:
        """Convert a database row to a SessionEvent."""
        return make_session_event(
            event_id=row["id"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            sequence=row["sequence"],
            event_type=row["event_type"],
            visibility=row["visibility"],
            payload=json.loads(row["payload"]) if row["payload"] else {},
            effective_scope=json.loads(row["effective_scope"]) if row["effective_scope"] else {},
            trace_id=row["trace_id"],
            span_id=row["span_id"],
            created_at=row["created_at"],
            task_id=row["task_id"],
        )


# Register as implementing the protocol
StorageBackend.register(SqliteStorageBackend)
