"""Upgrade revision 012 peer records in Alembic and standalone SQLite."""

from sqlalchemy import inspect
from sqlalchemy.engine import Connection


def upgrade_peer_calls(connection: Connection) -> None:
    """Keep the physical primary key, preserving old unowned records for reconciliation."""
    table = "outbound_a2a_calls"
    if "operation_id" in {c["name"] for c in inspect(connection).get_columns(table)}:
        return
    execute = connection.exec_driver_sql
    execute(f"ALTER TABLE {table} RENAME COLUMN tool_call_id TO operation_id")
    for column in (
        "tool_call_id VARCHAR(128) NOT NULL DEFAULT ''",
        "task_id VARCHAR(128)",
        "session_id VARCHAR(128)",
        "scope_key VARCHAR(64)",
        "target_digest VARCHAR(64)",
        "request_digest VARCHAR(64)",
        "external_context_id VARCHAR(200)",
        "resume_count INTEGER NOT NULL DEFAULT 0",
        "version INTEGER NOT NULL DEFAULT 0",
    ):
        execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    # 011 guarantees a unique thread owner. Nothing in 012 proves task ownership.
    execute(f"""
        UPDATE {table} SET tool_call_id = operation_id,
            session_id = (SELECT id FROM sessions WHERE thread_id = {table}.thread_id),
            scope_key = (SELECT scope_key FROM sessions WHERE thread_id = {table}.thread_id)
    """)
    execute(f"CREATE INDEX idx_peer_session ON {table}(session_id, scope_key)")
    execute(f"CREATE INDEX idx_peer_task ON {table}(task_id, scope_key)")
    execute(f"CREATE INDEX idx_peer_call ON {table}(thread_id, tool_call_id)")
