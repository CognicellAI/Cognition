"""Persist outbound A2A call progress for existing runtime databases."""

from alembic import op

from server.app.storage.schema import outbound_a2a_calls_table

revision = "012"
down_revision = "011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    outbound_a2a_calls_table.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    outbound_a2a_calls_table.drop(op.get_bind())
