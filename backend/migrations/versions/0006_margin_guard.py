"""Margin guard: end customers, call ledger, meter batches, plans, policies, deals, verifications, audit."""

from alembic import op
import sqlalchemy as sa

revision = "0006_margin_guard"
down_revision = "0005_shared_rate_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "end_customers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(100), nullable=False, index=True),
        sa.Column("external_ref", sa.String(100), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("plan_key", sa.String(30), nullable=False),
        sa.Column("stripe_customer_id", sa.String(100), nullable=False, unique=True),
        sa.Column("stripe_subscription_id", sa.String(100), nullable=False),
        sa.Column("stripe_clock_id", sa.String(100)),
        sa.Column("period_start", sa.Integer(), nullable=False),
        sa.Column("period_end", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "external_ref", name="uq_end_customer_tenant_ref"),
    )
    op.create_table(
        "meter_batches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(100), nullable=False, index=True),
        sa.Column("end_customer_id", sa.String(36), sa.ForeignKey("end_customers.id"), nullable=False, index=True),
        sa.Column("stripe_customer_id", sa.String(100), nullable=False),
        sa.Column("value", sa.BigInteger(), nullable=False),
        sa.Column("identifier", sa.String(80), nullable=False, unique=True),
        sa.Column("meter_timestamp", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_meter_batches_status_next", "meter_batches", ["status", "next_attempt_at"])
    op.create_table(
        "calls",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(100), nullable=False, index=True),
        sa.Column("end_customer_id", sa.String(36), sa.ForeignKey("end_customers.id"), nullable=False),
        sa.Column("call_id", sa.String(100), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column("billable_minutes", sa.BigInteger(), nullable=False),
        sa.Column("cost_stt_micros", sa.BigInteger(), nullable=False),
        sa.Column("cost_llm_micros", sa.BigInteger(), nullable=False),
        sa.Column("cost_tts_micros", sa.BigInteger(), nullable=False),
        sa.Column("cost_telephony_micros", sa.BigInteger(), nullable=False),
        sa.Column("cost_total_micros", sa.BigInteger(), nullable=False),
        sa.Column("attributes_json", sa.Text()),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("meter_batch_id", sa.String(36), sa.ForeignKey("meter_batches.id")),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("row_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "call_id", name="uq_call_tenant_call_id"),
    )
    op.create_index("ix_calls_end_customer_started", "calls", ["end_customer_id", "started_at"])
    op.create_table(
        "pricing_plans",
        sa.Column("tenant_id", sa.String(100), primary_key=True),
        sa.Column("plan_key", sa.String(30), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("tiers_json", sa.JSON(), nullable=False),
        sa.Column("platform_fee_cents", sa.BigInteger(), nullable=False),
        sa.Column("stripe_metered_price_id", sa.String(100)),
        sa.Column("stripe_platform_price_id", sa.String(100)),
    )
    op.create_table(
        "margin_policies",
        sa.Column("tenant_id", sa.String(100), primary_key=True),
        sa.Column("floor_bps", sa.Integer(), nullable=False),
        sa.Column("at_risk_band_bps", sa.Integer(), nullable=False),
        sa.Column("notice_days", sa.Integer(), nullable=False),
        sa.Column("default_cost_micros_per_min", sa.BigInteger(), nullable=False),
        sa.Column("min_basis_minutes", sa.Integer(), nullable=False),
        sa.Column("enforcement_mode", sa.String(20), nullable=False),
        sa.Column("stripe_meter_id", sa.String(100)),
        sa.Column("first_call_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "deal_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(100), nullable=False),
        sa.Column("end_customer_id", sa.String(36), sa.ForeignKey("end_customers.id"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("params_json", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(255), nullable=False),
        sa.Column("requester_kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("decision_json", sa.JSON()),
        sa.Column("approver", sa.String(255)),
        sa.Column("override_reason", sa.Text()),
        sa.Column("stripe_object_id", sa.String(100)),
        sa.Column("effective_at", sa.DateTime(timezone=True)),
        sa.Column("notice_due_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_deal_requests_tenant_created", "deal_requests", ["tenant_id", "created_at"])
    op.create_table(
        "invoice_verifications",
        sa.Column("stripe_invoice_id", sa.String(100), primary_key=True),
        sa.Column("tenant_id", sa.String(100), nullable=False, index=True),
        sa.Column("end_customer_id", sa.String(36), sa.ForeignKey("end_customers.id"), nullable=False),
        sa.Column("period_start", sa.Integer(), nullable=False),
        sa.Column("period_end", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("stripe_quantity", sa.BigInteger()),
        sa.Column("ledger_quantity", sa.BigInteger()),
        sa.Column("stripe_amount_cents", sa.BigInteger()),
        sa.Column("expected_amount_cents", sa.BigInteger()),
        sa.Column("correction_cents", sa.BigInteger()),
        sa.Column("invoice_total_cents", sa.BigInteger()),
        sa.Column("ledger_cost_micros", sa.BigInteger()),
        sa.Column("realized_margin_bps", sa.Integer()),
        sa.Column("card_last4", sa.String(4)),
        sa.Column("diff_json", sa.JSON()),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(100), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("actor_kind", sa.String(20), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("subject_type", sa.String(40), nullable=False),
        sa.Column("subject_id", sa.String(100), nullable=False),
        sa.Column("details_json", sa.JSON()),
        sa.Column("request_id", sa.String(100)),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("row_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_events_tenant_created", "audit_events", ["tenant_id", "created_at"])
    op.create_table(
        "chain_heads",
        sa.Column("tenant_id", sa.String(100), primary_key=True),
        sa.Column("chain", sa.String(20), primary_key=True),
        sa.Column("last_hash", sa.String(64), nullable=False),
        sa.Column("length", sa.Integer(), nullable=False),
    )
    with op.batch_alter_table("dashboard_users") as batch:
        batch.add_column(sa.Column("role", sa.String(30), nullable=False, server_default="finance_admin"))
        batch.drop_index("ix_dashboard_users_customer_id")
        batch.create_index("ix_dashboard_users_customer_id", ["customer_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("dashboard_users") as batch:
        batch.drop_index("ix_dashboard_users_customer_id")
        batch.create_index("ix_dashboard_users_customer_id", ["customer_id"], unique=True)
        batch.drop_column("role")
    op.drop_table("chain_heads")
    op.drop_index("ix_audit_events_tenant_created", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_table("invoice_verifications")
    op.drop_index("ix_deal_requests_tenant_created", table_name="deal_requests")
    op.drop_table("deal_requests")
    op.drop_table("margin_policies")
    op.drop_table("pricing_plans")
    op.drop_index("ix_calls_end_customer_started", table_name="calls")
    op.drop_table("calls")
    op.drop_index("ix_meter_batches_status_next", table_name="meter_batches")
    op.drop_table("meter_batches")
    op.drop_table("end_customers")
