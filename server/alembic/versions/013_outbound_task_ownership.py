"""Bind outbound operations to scoped tasks and immutable request digests."""

from alembic import op

from server.app.storage.outbound_migration import upgrade_peer_calls

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade existing installations. Fresh installs already use the current table."""
    upgrade_peer_calls(op.get_bind())


def downgrade() -> None:
    """Refuse to discard task identities or collapse concurrent operation keys."""
    conn = op.get_bind()
    if conn.exec_driver_sql(
        "SELECT 1 FROM outbound_a2a_calls WHERE task_id IS NOT NULL LIMIT 1"
    ).first():
        raise RuntimeError("Retire task-owned outbound calls before downgrading to 012")
    for name in ("idx_peer_session", "idx_peer_task", "idx_peer_call"):
        op.drop_index(name, table_name="outbound_a2a_calls")
    for column in (
        "version",
        "resume_count",
        "external_context_id",
        "request_digest",
        "target_digest",
        "scope_key",
        "session_id",
        "task_id",
        "tool_call_id",
    ):
        op.drop_column("outbound_a2a_calls", column)
    conn.exec_driver_sql(
        "ALTER TABLE outbound_a2a_calls RENAME COLUMN operation_id TO tool_call_id"
    )
