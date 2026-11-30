"""Enforce lifecycle admission uniqueness and index scoped session requests."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None

_FOREGROUND = "status IN ('queued','starting','active','waiting_for_approval','stalled','aborting')"


def upgrade() -> None:
    db = op.get_bind()
    postgres = db.dialect.name == "postgresql"
    legacy_key = (
        "metadata->>'idempotency_key'"
        if postgres
        else "json_extract(metadata, '$.idempotency_key')"
    )
    key_type = (
        "json_typeof(CAST(metadata AS json)->'idempotency_key')"
        if postgres
        else "json_type(metadata, '$.idempotency_key')"
    )
    string_type = "string" if postgres else "text"
    if postgres:
        db.exec_driver_sql("LOCK TABLE sessions, session_runs IN SHARE ROW EXCLUSIVE MODE")

    # Finish preflight before the first schema change (including on SQLite).
    problems = {}
    for label, query in (
        (
            "session keys",
            f"SELECT id, count(*) OVER (PARTITION BY scope_key, {legacy_key}) AS n FROM sessions WHERE {legacy_key} IS NOT NULL",
        ),
        (
            "invalid legacy keys",
            f"SELECT id, 2 AS n FROM sessions WHERE {legacy_key} IS NOT NULL AND ({key_type} <> '{string_type}' OR length({legacy_key}) > 200)",
        ),
        (
            "foreground runs",
            f"SELECT id, count(*) OVER (PARTITION BY session_id) AS n FROM session_runs WHERE {_FOREGROUND}",
        ),
        (
            "run keys",
            "SELECT id, count(*) OVER (PARTITION BY session_id, idempotency_key) AS n FROM session_runs WHERE idempotency_key IS NOT NULL",
        ),
    ):
        rows = (
            db.exec_driver_sql(
                f"SELECT id FROM ({query}) AS inventory WHERE n > 1 ORDER BY id LIMIT 20"
            )
            .scalars()
            .all()
        )
        if rows:
            problems[label] = rows
    if problems:
        raise RuntimeError(
            f"Resolve admission conflicts before migration (up to 20 record IDs per class): {problems}"
        )

    columns = {c["name"] for c in sa.inspect(db).get_columns("sessions")}
    for name, length in (("idempotency_key", 200), ("request_digest", 64)):
        if name not in columns:
            op.add_column("sessions", sa.Column(name, sa.String(length)))
    db.exec_driver_sql(
        f"UPDATE sessions SET idempotency_key = {legacy_key} WHERE idempotency_key IS NULL AND {legacy_key} IS NOT NULL"
    )
    db.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_session_request ON sessions(scope_key, idempotency_key)"
    )
    db.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_run_request ON session_runs(session_id, idempotency_key)"
    )
    db.exec_driver_sql(
        f"CREATE UNIQUE INDEX IF NOT EXISTS uq_run_foreground ON session_runs(session_id) WHERE {_FOREGROUND}"
    )


def downgrade() -> None:
    op.drop_index("uq_run_foreground", table_name="session_runs")
    op.drop_index("uq_run_request", table_name="session_runs")
    op.drop_index("uq_session_request", table_name="sessions")
    op.drop_column("sessions", "request_digest")
    op.drop_column("sessions", "idempotency_key")
