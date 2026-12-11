from datetime import datetime, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app.models import InvoiceVerification, MeterBatch
from app.worker import tick
from tests.factories import add_calls, ts

NOW = ts("2027-01-10") + 900
PERIOD = (ts("2026-12-10"), ts("2027-01-10"))


@pytest.fixture()
def db_factory(db_engine):
    return sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)


def _at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


def _verified_row(db, tenant, fake_stripe, *, diff, updated_at: int) -> None:
    """A verified invoice whose charge never completed: draft + held at Stripe, ledger matches (100 min × 12¢)."""
    ec = tenant.customers["bluefin"]
    add_calls(db, ec, minutes=100, cost_micros_per_min=60_000, calls=4, batch_status="sent")
    fake_stripe.add_draft_invoice("in_retry", "cus_bluefin", quantity=100, amount_cents=1_200,
                                  period_start=PERIOD[0], period_end=PERIOD[1])
    db.add(InvoiceVerification(
        stripe_invoice_id="in_retry", tenant_id=tenant.tenant_id, end_customer_id=ec.id,
        period_start=PERIOD[0], period_end=PERIOD[1], status="verified", diff_json=diff,
        first_seen_at=_at(NOW - 300), updated_at=_at(updated_at)))
    db.commit()


def _row(db) -> InvoiceVerification:
    db.expire_all()
    return db.get(InvoiceVerification, "in_retry")


def test_tick_pays_a_verified_invoice_whose_finalize_failed(db, db_factory, tenant, fake_stripe):
    """R-18: a verified row carrying last_error is re-driven by the worker and ends up paid."""
    _verified_row(db, tenant, fake_stripe, diff={"last_error": "Stripe timed out"}, updated_at=NOW - 5)
    result = tick(db_factory, fake_stripe, now=NOW)
    row = _row(db)
    assert result["redriven"] == 1
    assert row.status == "paid" and row.card_last4 == "4242"
    assert [n for n, _ in fake_stripe.calls].count("finalize_and_pay") == 1


def test_tick_redrives_a_verified_invoice_idle_past_two_minutes(db, db_factory, tenant, fake_stripe):
    """R-22: crash between the write-ahead commit and finalize (no last_error) → re-driven after 120 s."""
    _verified_row(db, tenant, fake_stripe, diff=None, updated_at=NOW - 121)
    assert tick(db_factory, fake_stripe, now=NOW)["redriven"] == 1
    assert _row(db).status == "paid"


def test_tick_leaves_a_recent_verified_invoice_alone(db, db_factory, tenant, fake_stripe):
    _verified_row(db, tenant, fake_stripe, diff=None, updated_at=NOW - 30)
    assert tick(db_factory, fake_stripe, now=NOW)["redriven"] == 0
    assert _row(db).status == "verified"
    assert "finalize_and_pay" not in [n for n, _ in fake_stripe.calls]


def test_tick_without_recheck_skips_verification(db, db_factory, tenant, fake_stripe):
    _verified_row(db, tenant, fake_stripe, diff={"last_error": "boom"}, updated_at=NOW - 5)
    result = tick(db_factory, fake_stripe, now=NOW, recheck=False)
    assert result["redriven"] == 0 and result["rechecked"] == 0
    assert _row(db).status == "verified"


def test_tick_meters_new_calls(db, db_factory, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    result = tick(db_factory, fake_stripe, now=NOW)
    assert result["metering"] == {"sent": 1, "failed": 0, "dead": 0}
    db.expire_all()
    assert db.query(MeterBatch).one().status == "sent"


def test_tick_without_gateway_only_runs_legacy_outbox(db, db_factory, tenant):
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    result = tick(db_factory, None, now=NOW)
    assert result["metering"] is None and result["legacy_sent"] == 0
    assert db.query(MeterBatch).count() == 0
