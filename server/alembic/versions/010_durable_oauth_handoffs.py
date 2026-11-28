"""Keep resumable, expiring MCP OAuth handoffs in shared storage."""

from alembic import op

from server.app.storage.schema import mcp_handoffs

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    mcp_handoffs.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    mcp_handoffs.drop(op.get_bind())
