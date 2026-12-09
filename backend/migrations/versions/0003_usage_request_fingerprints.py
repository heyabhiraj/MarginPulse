"""Store payload fingerprints for usage idempotency."""

from alembic import op
import sqlalchemy as sa

revision = "0003_usage_request_fingerprints"
down_revision = "0002_dashboard_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usage_events",
        sa.Column("request_hash", sa.String(64), nullable=False, server_default="legacy"),
    )


def downgrade() -> None:
    op.drop_column("usage_events", "request_hash")
