"""Verify checkpoint ownership before exposing scoped graph views."""

import sqlalchemy as sa
from alembic import op

revision = "011"
down_revision = "010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("LOCK TABLE sessions IN SHARE ROW EXCLUSIVE MODE")
    conflicts = (
        db.exec_driver_sql("""SELECT id FROM sessions WHERE thread_id IN
        (SELECT thread_id FROM sessions GROUP BY thread_id HAVING count(*) > 1) ORDER BY id LIMIT 20""")
        .scalars()
        .all()
    )
    if conflicts:
        raise RuntimeError(f"Ambiguous checkpoint owner session IDs: {conflicts}")
    if (
        sa.inspect(db).has_table("store")
        and db.exec_driver_sql(
            "SELECT 1 FROM store WHERE prefix='cognition-scope-v1' OR prefix LIKE 'cognition-scope-v1.%' LIMIT 1"
        ).first()
    ):
        raise RuntimeError(
            "Reserved Store namespace already exists. Verify ownership before cutover."
        )
    db.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_checkpoint_owner ON sessions(thread_id)"
    )


def downgrade() -> None:
    op.drop_index("uq_checkpoint_owner", table_name="sessions")
