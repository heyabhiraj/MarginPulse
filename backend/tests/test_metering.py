import pytest

from app.metering import SendReport, claim_batches, run_metering_tick, send_due_batches
from app.models import AuditEvent, Call, MeterBatch
from app.stripe_gateway import DuplicateMeterEvent
from tests.factories import add_calls

def test_claim_groups_calls_per_customer(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=30, cost_micros_per_min=125_000, calls=3)
    batches = claim_batches(db, now=1000)
    assert [(b.end_customer_id, b.value, b.identifier.startswith("mpb_")) for b in batches] == [(tenant.customers["bluefin"].id, 30, True)]

def test_zero_minute_calls_are_never_claimed(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=0, cost_micros_per_min=125_000, calls=1)
    assert claim_batches(db, now=1000) == []

def test_send_success(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    report = run_metering_tick(db, fake_stripe, now=1000)
    assert report.sent == 1
    name, kwargs = fake_stripe.calls[-1]
    assert name == "send_meter_event" and kwargs["value"] == 12 and kwargs["stripe_customer_id"] == "cus_lantern" and kwargs["event_name"] == "voice_minutes"
    assert db.query(MeterBatch).one().status == "sent"

def test_failure_backs_off_then_dead_letters(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=5, cost_micros_per_min=45_000, calls=1)
    claim_batches(db, now=0)
    for attempt in range(1, 9):
        fake_stripe.fail_next["send_meter_event"] = RuntimeError("boom")
        send_due_batches(db, fake_stripe, event_name="voice_minutes", now=10_000 * attempt)
    batch = db.query(MeterBatch).one()
    assert batch.status == "dead" and batch.attempts == 8

def test_claimed_unsent_batch_is_resent_with_same_identifier(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["northwind"], minutes=4, cost_micros_per_min=55_000, calls=1)
    claimed = claim_batches(db, now=100)            # worker "dies" here
    run_metering_tick(db, fake_stripe, now=200)
    sends = [k for n, k in fake_stripe.calls if n == "send_meter_event"]
    assert len(sends) == 1 and sends[0]["identifier"] == claimed[0].identifier
    assert db.query(MeterBatch).count() == 1


# --- additions beyond the brief -------------------------------------------------------------------------

def test_duplicate_identifier_counts_as_sent(db, tenant, fake_stripe):
    """R-26: the first send reached Stripe but its response was lost; the retry is rejected as a duplicate."""
    add_calls(db, tenant.customers["bluefin"], minutes=7, cost_micros_per_min=125_000, calls=1)
    [batch] = claim_batches(db, now=1000)
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id="cus_bluefin", value=7,
                                 identifier=batch.identifier, timestamp=1000)
    report = send_due_batches(db, fake_stripe, event_name="voice_minutes", now=1000)
    assert report == SendReport(sent=1, failed=0, dead=0)
    row = db.query(MeterBatch).one()
    assert row.status == "sent" and row.attempts == 0 and row.last_error is None and row.sent_at is not None
    assert fake_stripe.meter_event_total(meter_id="mtr_test", stripe_customer_id="cus_bluefin", start=0, end=2000) == 7


def test_fake_gateway_rejects_a_repeated_identifier(fake_stripe):
    args = dict(event_name="voice_minutes", stripe_customer_id="cus_x", value=3, identifier="mpb_same", timestamp=1)
    fake_stripe.send_meter_event(**args)
    with pytest.raises(DuplicateMeterEvent):
        fake_stripe.send_meter_event(**args)
    assert len(fake_stripe.meter_events) == 1


def test_claim_batches_per_customer_and_never_rebatches(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=30, cost_micros_per_min=125_000, calls=3)
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    batches = claim_batches(db, now=1000)
    assert sorted((b.stripe_customer_id, b.value, b.meter_timestamp, b.status, b.next_attempt_at) for b in batches) == [
        ("cus_bluefin", 30, 1000, "pending", 1000), ("cus_lantern", 12, 1000, "pending", 1000)]
    assert all(b.identifier == f"mpb_{b.id}" for b in batches)
    assert db.query(Call).filter(Call.meter_batch_id.is_(None)).count() == 0
    assert claim_batches(db, now=1001) == []


def test_failure_records_backoff_and_error(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=5, cost_micros_per_min=45_000, calls=1)
    claim_batches(db, now=0)
    fake_stripe.fail_next["send_meter_event"] = RuntimeError("x" * 5_000)
    report = send_due_batches(db, fake_stripe, event_name="voice_minutes", now=100)
    batch = db.query(MeterBatch).one()
    assert report == SendReport(sent=0, failed=1, dead=0)
    assert batch.status == "pending" and batch.attempts == 1 and batch.next_attempt_at == 102
    assert len(batch.last_error) <= 1_000
    # not due yet: no send attempt
    assert send_due_batches(db, fake_stripe, event_name="voice_minutes", now=101) == SendReport(0, 0, 0)


def test_dead_letter_is_audited(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=5, cost_micros_per_min=45_000, calls=1)
    claim_batches(db, now=0)
    for attempt in range(1, 9):
        fake_stripe.fail_next["send_meter_event"] = RuntimeError("boom")
        report = send_due_batches(db, fake_stripe, event_name="voice_minutes", now=10_000 * attempt)
    assert report == SendReport(sent=0, failed=0, dead=1)
    audit = db.query(AuditEvent).filter_by(action="meter.batch_dead").one()
    assert audit.tenant_id == "aurva" and audit.subject_id == db.query(MeterBatch).one().id
