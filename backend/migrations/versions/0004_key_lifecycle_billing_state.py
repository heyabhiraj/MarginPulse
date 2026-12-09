"""Add API key lifecycle and tenant billing state."""

from alembic import op
import sqlalchemy as sa

revision = "0004_key_lifecycle_billing_state"
down_revision = "0003_usage_request_fingerprints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("name", sa.String(100), nullable=False, server_default="API key"))
    op.add_column("api_keys", sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("dashboard_users", sa.Column("session_version", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("billing_events", sa.Column("data_json", sa.Text(), nullable=False, server_default="{}"))
    op.create_table(
        "tenant_billing",
        sa.Column("customer_id", sa.String(100), primary_key=True),
        sa.Column("stripe_subscription_id", sa.String(100), nullable=True),
        sa.Column("subscription_status", sa.String(50), nullable=False, server_default="not_started"),
        sa.Column("payment_status", sa.String(50), nullable=False, server_default="unknown"),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("tenant_billing")
    op.drop_column("billing_events", "data_json")
    op.drop_column("dashboard_users", "session_version")
    op.drop_column("api_keys", "revoked_at")
    op.drop_column("api_keys", "name")
