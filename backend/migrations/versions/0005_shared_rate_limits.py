"""Persist rate-limit windows across API workers."""

from alembic import op
import sqlalchemy as sa

revision = "0005_shared_rate_limits"
down_revision = "0004_key_lifecycle_billing_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_rate_limit_buckets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("client_hash", sa.String(64), nullable=False),
        sa.Column("window_start", sa.Integer(), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("client_hash", "window_start", name="uq_api_rate_limit_client_window"),
    )
    op.create_index("ix_api_rate_limit_buckets_client_hash", "api_rate_limit_buckets", ["client_hash"])


def downgrade() -> None:
    op.drop_index("ix_api_rate_limit_buckets_client_hash", table_name="api_rate_limit_buckets")
    op.drop_table("api_rate_limit_buckets")
