"""Initial tenant, analysis, usage, and billing tables."""

from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("customer_id", sa.String(100), nullable=False, index=True),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "analyses",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("customer_id", sa.String(100), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=False),
    )
    op.create_table(
        "usage_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("customer_id", sa.String(100), nullable=False, index=True),
        sa.Column("operation_id", sa.String(100), nullable=False, index=True),
        sa.Column("operation_type", sa.String(50), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Float(), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("billing_status", sa.String(30), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("analysis_id", sa.String(36), sa.ForeignKey("analyses.id")),
        sa.UniqueConstraint("customer_id", "idempotency_key", name="uq_usage_customer_idempotency"),
    )
    op.create_table(
        "meter_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("usage_event_id", sa.Integer(), sa.ForeignKey("usage_events.id"), nullable=False, unique=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("last_error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "billing_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("stripe_event_id", sa.String(255), nullable=False, unique=True, index=True),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("customer_id", sa.String(100), index=True),
        sa.Column("status", sa.String(50), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "stripe_customers",
        sa.Column("customer_id", sa.String(100), primary_key=True),
        sa.Column("stripe_customer_id", sa.String(100), nullable=False, unique=True),
    )


def downgrade() -> None:
    op.drop_table("stripe_customers")
    op.drop_table("billing_events")
    op.drop_table("meter_outbox")
    op.drop_table("usage_events")
    op.drop_table("analyses")
    op.drop_table("api_keys")
