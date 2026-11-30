"""Persist bounded token buckets for PostgreSQL replicas."""

from alembic import op

from server.app.storage.schema import rate_budgets_table

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    rate_budgets_table.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    rate_budgets_table.drop(op.get_bind())
