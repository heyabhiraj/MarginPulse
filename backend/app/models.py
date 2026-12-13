import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, BigInteger, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Tenant(Base):
    """One company. Seeded tenants use the platform Stripe key; self-serve ones store their own (Fernet-encrypted)."""

    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20))  # "seeded" | "self_serve"
    stripe_key_enc: Mapped[str | None] = mapped_column(Text)
    stripe_account_id: Mapped[str | None] = mapped_column(String(100))
    stripe_account_name: Mapped[str | None] = mapped_column(String(200))
    stripe_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    usage_unit: Mapped[str | None] = mapped_column(String(20))  # minutes|tokens|requests|custom; NULL until picked
    unit_label: Mapped[str | None] = mapped_column(String(50))
    event_cursor: Mapped[str | None] = mapped_column(String(200))  # "<created>:<event id>"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class APIKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(100), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100), default="API key")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class APIRateLimitBucket(Base):
    __tablename__ = "api_rate_limit_buckets"
    __table_args__ = (
        UniqueConstraint("client_hash", "window_start", name="uq_api_rate_limit_client_window"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_hash: Mapped[str] = mapped_column(String(64), index=True)
    window_start: Mapped[int] = mapped_column(Integer)
    request_count: Mapped[int] = mapped_column(Integer, default=0)


class DashboardUser(Base):
    __tablename__ = "dashboard_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(100), index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    role: Mapped[str] = mapped_column(String(30), default="finance_admin", server_default="finance_admin")
    password_hash: Mapped[str] = mapped_column(String(200))
    session_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Analysis(Base):
    __tablename__ = "analyses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(100), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    result_json: Mapped[str] = mapped_column(Text)
    usage: Mapped[list["UsageEvent"]] = relationship(back_populates="analysis")


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (
        UniqueConstraint("customer_id", "idempotency_key", name="uq_usage_customer_idempotency"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(100), index=True)
    operation_id: Mapped[str] = mapped_column(String(100), index=True)
    operation_type: Mapped[str] = mapped_column(String(50))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[float] = mapped_column(Float)
    idempotency_key: Mapped[str] = mapped_column(String(255))
    request_hash: Mapped[str] = mapped_column(String(64), default="legacy")
    billing_status: Mapped[str] = mapped_column(String(30), default="pending")
    result_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    analysis_id: Mapped[str | None] = mapped_column(ForeignKey("analyses.id"))
    analysis: Mapped[Analysis | None] = relationship(back_populates="usage")
    outbox: Mapped["MeterOutbox | None"] = relationship(back_populates="usage", uselist=False)


class MeterOutbox(Base):
    __tablename__ = "meter_outbox"

    id: Mapped[int] = mapped_column(primary_key=True)
    usage_event_id: Mapped[int] = mapped_column(ForeignKey("usage_events.id"), unique=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    usage: Mapped[UsageEvent] = relationship(back_populates="outbox")


class BillingEvent(Base):
    __tablename__ = "billing_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    stripe_event_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(100))
    customer_id: Mapped[str | None] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(50))
    data_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class TenantBilling(Base):
    __tablename__ = "tenant_billing"

    customer_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(100))
    subscription_status: Mapped[str] = mapped_column(String(50), default="not_started")
    payment_status: Mapped[str] = mapped_column(String(50), default="unknown")
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class StripeCustomer(Base):
    __tablename__ = "stripe_customers"

    customer_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    stripe_customer_id: Mapped[str] = mapped_column(String(100), unique=True)


def new_id() -> str:
    return str(uuid.uuid4())


class EndCustomer(Base):
    __tablename__ = "end_customers"
    __table_args__ = (UniqueConstraint("tenant_id", "external_ref", name="uq_end_customer_tenant_ref"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    external_ref: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    country: Mapped[str] = mapped_column(String(2))
    plan_key: Mapped[str] = mapped_column(String(30))
    stripe_customer_id: Mapped[str] = mapped_column(String(100), unique=True)
    stripe_subscription_id: Mapped[str] = mapped_column(String(100))
    stripe_clock_id: Mapped[str | None] = mapped_column(String(100))
    period_start: Mapped[int] = mapped_column(Integer)
    period_end: Mapped[int] = mapped_column(Integer)
    stripe_alert_id: Mapped[str | None] = mapped_column(String(100))
    alert_threshold_units: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class MeterBatch(Base):
    __tablename__ = "meter_batches"
    __table_args__ = (Index("ix_meter_batches_status_next", "status", "next_attempt_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    end_customer_id: Mapped[str] = mapped_column(ForeignKey("end_customers.id"), index=True)
    stripe_customer_id: Mapped[str] = mapped_column(String(100))
    value: Mapped[int] = mapped_column(BigInteger)
    identifier: Mapped[str] = mapped_column(String(80), unique=True)
    meter_timestamp: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Call(Base):
    __tablename__ = "calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "call_id", name="uq_call_tenant_call_id"),
        Index("ix_calls_end_customer_started", "end_customer_id", "started_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    end_customer_id: Mapped[str] = mapped_column(ForeignKey("end_customers.id"))
    call_id: Mapped[str] = mapped_column(String(100))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int] = mapped_column(Integer)
    billable_minutes: Mapped[int] = mapped_column(BigInteger)
    billable_units = synonym("billable_minutes")  # unit-neutral name; the column keeps its legacy name
    unit: Mapped[str | None] = mapped_column(String(20))  # minutes|tokens|requests|custom
    raw_quantity: Mapped[int | None] = mapped_column(BigInteger)  # seconds for minutes, else the quantity sent
    # usage-endpoint rows: component -> micros. NULL marks a voice row (margin, chain), so an explicit None must be
    # stored as SQL NULL, never as the JSON text 'null'.
    costs_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    cost_stt_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    cost_llm_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    cost_tts_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    cost_telephony_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    cost_total_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    attributes_json: Mapped[str | None] = mapped_column(Text)
    payload_hash: Mapped[str] = mapped_column(String(64))
    meter_batch_id: Mapped[str | None] = mapped_column(ForeignKey("meter_batches.id"))
    prev_hash: Mapped[str] = mapped_column(String(64))
    row_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class PricingPlan(Base):
    __tablename__ = "pricing_plans"

    tenant_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    plan_key: Mapped[str] = mapped_column(String(30), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    tiers_json: Mapped[list] = mapped_column(JSON)  # [{"up_to", "unit_amount_micros"}], micros per display unit
    platform_fee_cents: Mapped[int] = mapped_column(BigInteger)
    stripe_metered_price_id: Mapped[str | None] = mapped_column(String(100))
    stripe_platform_price_id: Mapped[str | None] = mapped_column(String(100))
    collection_method: Mapped[str] = mapped_column(String(30), default="charge_automatically",
                                                   server_default="charge_automatically")
    days_until_due: Mapped[int | None] = mapped_column(Integer)
    stripe_product_id: Mapped[str | None] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # [{"version", "metered_price_id", "platform_price_id", "tiers", "platform_fee_cents"}] of earlier versions
    previous_prices: Mapped[list | None] = mapped_column(JSON)
    # "flat": bill the real quantity. "cost_weighted": bill units scaled to each event's cost at target_margin_bps
    billing_basis: Mapped[str] = mapped_column(String(20), default="flat", server_default="flat")
    target_margin_bps: Mapped[int | None] = mapped_column(Integer)


class MarginPolicy(Base):
    __tablename__ = "margin_policies"

    tenant_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    floor_bps: Mapped[int] = mapped_column(Integer, default=2500)
    at_risk_band_bps: Mapped[int] = mapped_column(Integer, default=500)
    notice_days: Mapped[int] = mapped_column(Integer, default=14)
    default_cost_micros_per_min: Mapped[int] = mapped_column(BigInteger, default=60000)
    min_basis_minutes: Mapped[int] = mapped_column(Integer, default=500)
    enforcement_mode: Mapped[str] = mapped_column(String(20), default="shadow")
    stripe_meter_id: Mapped[str | None] = mapped_column(String(100))
    first_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DealRequest(Base):
    __tablename__ = "deal_requests"
    __table_args__ = (Index("ix_deal_requests_tenant_created", "tenant_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(100))
    end_customer_id: Mapped[str] = mapped_column(ForeignKey("end_customers.id"))
    kind: Mapped[str] = mapped_column(String(20))
    params_json: Mapped[dict] = mapped_column(JSON)
    requested_by: Mapped[str] = mapped_column(String(255))
    requester_kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30))
    decision_json: Mapped[dict | None] = mapped_column(JSON)
    approver: Mapped[str | None] = mapped_column(String(255))
    override_reason: Mapped[str | None] = mapped_column(Text)
    stripe_object_id: Mapped[str | None] = mapped_column(String(100))
    stripe_quote_id: Mapped[str | None] = mapped_column(String(100))
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notice_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class InvoiceVerification(Base):
    __tablename__ = "invoice_verifications"

    stripe_invoice_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    end_customer_id: Mapped[str] = mapped_column(ForeignKey("end_customers.id"))
    period_start: Mapped[int] = mapped_column(Integer)
    period_end: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30))
    stripe_quantity: Mapped[int | None] = mapped_column(BigInteger)
    ledger_quantity: Mapped[int | None] = mapped_column(BigInteger)
    stripe_amount_cents: Mapped[int | None] = mapped_column(BigInteger)
    expected_amount_cents: Mapped[int | None] = mapped_column(BigInteger)
    correction_cents: Mapped[int | None] = mapped_column(BigInteger)
    invoice_total_cents: Mapped[int | None] = mapped_column(BigInteger)
    ledger_cost_micros: Mapped[int | None] = mapped_column(BigInteger)
    realized_margin_bps: Mapped[int | None] = mapped_column(Integer)
    card_last4: Mapped[str | None] = mapped_column(String(4))
    diff_json: Mapped[dict | None] = mapped_column(JSON)
    collection_method: Mapped[str] = mapped_column(String(30), default="charge_automatically",
                                                   server_default="charge_automatically")
    hosted_invoice_url: Mapped[str | None] = mapped_column(Text)  # set once a send-invoice invoice is sent
    due_date: Mapped[int | None] = mapped_column(Integer)  # unix seconds; send-invoice invoices only
    footer_text: Mapped[str | None] = mapped_column(Text)  # the verified/released footer written to the draft
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_tenant_created", "tenant_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(100))
    actor: Mapped[str] = mapped_column(String(255))
    actor_kind: Mapped[str] = mapped_column(String(20))
    action: Mapped[str] = mapped_column(String(60))
    subject_type: Mapped[str] = mapped_column(String(40))
    subject_id: Mapped[str] = mapped_column(String(100))
    details_json: Mapped[dict | None] = mapped_column(JSON)
    request_id: Mapped[str | None] = mapped_column(String(100))
    prev_hash: Mapped[str] = mapped_column(String(64))
    row_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ChainHead(Base):
    __tablename__ = "chain_heads"

    tenant_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    chain: Mapped[str] = mapped_column(String(20), primary_key=True)
    last_hash: Mapped[str] = mapped_column(String(64))
    length: Mapped[int] = mapped_column(Integer, default=0)


class RateCard(Base):
    """What one model costs the company, per million tokens, so a call can send tokens instead of dollars."""
    __tablename__ = "rate_cards"

    tenant_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    model: Mapped[str] = mapped_column(String(80), primary_key=True)
    input_micros_per_million: Mapped[int] = mapped_column(BigInteger)
    output_micros_per_million: Mapped[int] = mapped_column(BigInteger)
    cached_input_micros_per_million: Mapped[int | None] = mapped_column(BigInteger)  # None: same as input
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class ProviderConnection(Base):
    """A read-only admin key for a model provider's cost report, encrypted; used only to check reported costs."""
    __tablename__ = "provider_connections"

    tenant_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    encrypted_key: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
