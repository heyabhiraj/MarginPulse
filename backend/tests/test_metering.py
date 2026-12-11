import pytest
from sqlalchemy.exc import OperationalError

from app.metering import (MAX_ATTEMPTS, SendReport, claim_batches, resolve_clock_times, run_metering_tick,
                          send_due_batches)
from app.models import AuditEvent, Call, EndCustomer, MeterBatch
from app.stripe_gateway import DuplicateMeterEvent
from tests.factories import add_calls
from tests.fakes import FakeStripeGateway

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


# --- fix round 1: per-batch isolation -------------------------------------------------------------------

def test_one_failing_batch_does_not_stall_others(db, tenant, fake_stripe, monkeypatch):
    """Bookkeeping that raises for batch A (its dead-letter audit) must not stop batch B in the same call."""
    add_calls(db, tenant.customers["lantern"], minutes=5, cost_micros_per_min=45_000, calls=1)
    add_calls(db, tenant.customers["bluefin"], minutes=7, cost_micros_per_min=125_000, calls=1)
    batches = {b.stripe_customer_id: b for b in claim_batches(db, now=0)}
    a, b = batches["cus_lantern"], batches["cus_bluefin"]
    a.attempts, b.next_attempt_at = MAX_ATTEMPTS - 1, 1  # A goes first; its next failure dead-letters it
    db.commit()

    def audit_down(*args, **kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr("app.metering.record_audit", audit_down)
    fake_stripe.fail_next["send_meter_event"] = RuntimeError("boom")
    assert send_due_batches(db, fake_stripe, event_name="voice_minutes", now=10) == SendReport(sent=1, failed=1, dead=0)
    db.expire_all()
    assert db.get(MeterBatch, b.id).status == "sent"
    row = db.get(MeterBatch, a.id)
    assert row.status == "pending" and row.attempts == MAX_ATTEMPTS - 1  # its bookkeeping was rolled back
    assert row.next_attempt_at == 40 and "audit store unavailable" in row.last_error  # deferred, not hogging ticks

    monkeypatch.undo()
    fake_stripe.fail_next["send_meter_event"] = RuntimeError("boom")
    assert send_due_batches(db, fake_stripe, event_name="voice_minutes", now=10_000) == SendReport(sent=0, failed=0, dead=1)
    db.expire_all()
    assert db.get(MeterBatch, a.id).status == "dead"
    assert [k["identifier"] for n, k in fake_stripe.calls if n == "send_meter_event"] == [
        a.identifier, b.identifier, a.identifier]


def test_lost_commit_after_a_send_resolves_as_a_duplicate(db, tenant, fake_stripe, monkeypatch):
    """Stripe accepted the event but our commit failed: the retry is a duplicate and the minutes count once."""
    add_calls(db, tenant.customers["bluefin"], minutes=7, cost_micros_per_min=125_000, calls=1)
    [batch] = claim_batches(db, now=0)
    real_commit = db.commit

    def commit_fails_once():
        monkeypatch.setattr(db, "commit", real_commit)
        raise OperationalError("COMMIT", {}, Exception("connection reset"))

    monkeypatch.setattr(db, "commit", commit_fails_once)
    assert send_due_batches(db, fake_stripe, event_name="voice_minutes", now=10) == SendReport(sent=0, failed=1, dead=0)
    db.expire_all()
    assert db.get(MeterBatch, batch.id).status == "pending"
    assert send_due_batches(db, fake_stripe, event_name="voice_minutes", now=100) == SendReport(sent=1, failed=0, dead=0)
    db.expire_all()
    assert db.get(MeterBatch, batch.id).status == "sent"
    assert fake_stripe.meter_event_total(meter_id="mtr_test", stripe_customer_id="cus_bluefin", start=0, end=200) == 7


def test_unlinked_customer_calls_not_claimed(db, tenant):
    unlinked = EndCustomer(tenant_id=tenant.tenant_id, external_ref="cc_pending", name="Pending Co", country="US",
                           plan_key="standard", stripe_customer_id="", stripe_subscription_id="",
                           period_start=0, period_end=0)
    db.add(unlinked)
    db.commit()
    add_calls(db, unlinked, minutes=9, cost_micros_per_min=60_000, calls=3)
    add_calls(db, tenant.customers["bluefin"], minutes=4, cost_micros_per_min=60_000, calls=1)
    assert [b.stripe_customer_id for b in claim_batches(db, now=1000)] == ["cus_bluefin"]
    assert db.query(Call).filter(Call.end_customer_id == unlinked.id, Call.meter_batch_id.is_(None)).count() == 3


def test_dead_batch_calls_never_reclaimed(db, tenant, fake_stripe):
    rows = add_calls(db, tenant.customers["lantern"], minutes=6, cost_micros_per_min=45_000, calls=2,
                     batch_status="dead")
    dead_id = rows[0].meter_batch_id
    assert claim_batches(db, now=1000) == []
    assert run_metering_tick(db, fake_stripe, now=2000) == SendReport(0, 0, 0)
    assert "send_meter_event" not in [n for n, _ in fake_stripe.calls]
    assert {c.meter_batch_id for c in db.query(Call)} == {dead_id}
    assert db.query(MeterBatch).one().status == "dead"


def test_test_clock_customers_are_stamped_with_clock_time(db, tenant, fake_stripe):
    """Stripe rejects a meter event later than the customer's test clock + 300 s ("The event timestamp cannot be in
    future"), and bills usage by clock time: a clocked customer's batch carries the clock's frozen time, read once
    per clock per claim; everyone else keeps wall time."""
    for name in ("bluefin", "northwind"):
        tenant.customers[name].stripe_clock_id = "clock_demo"
    db.commit()
    for name in ("bluefin", "lantern", "northwind"):
        add_calls(db, tenant.customers[name], minutes=10, cost_micros_per_min=45_000, calls=2)
    fake_stripe.now = 5_000  # the test clock, frozen well behind wall time
    assert run_metering_tick(db, fake_stripe, now=90_000).sent == 3
    sent = {k["stripe_customer_id"]: k["timestamp"] for n, k in fake_stripe.calls if n == "send_meter_event"}
    assert sent == {"cus_bluefin": 5_000, "cus_lantern": 90_000, "cus_northwind": 5_000}
    assert {b.stripe_customer_id: (b.meter_timestamp, b.next_attempt_at) for b in db.query(MeterBatch)} == {
        "cus_bluefin": (5_000, 90_000), "cus_lantern": (90_000, 90_000), "cus_northwind": (5_000, 90_000)}
    assert [n for n, _ in fake_stripe.calls].count("customer_now") == 1


def test_failing_clock_lookup_does_not_block_other_customers(db, tenant, fake_stripe, caplog):
    tenant.customers["bluefin"].stripe_clock_id = "clock_gone"
    tenant.customers["northwind"].stripe_clock_id = "clock_ok"
    db.commit()
    for name in ("bluefin", "lantern", "northwind"):
        add_calls(db, tenant.customers[name], minutes=10, cost_micros_per_min=45_000, calls=2)
    real = fake_stripe.customer_now

    def flaky(stripe_customer_id):
        if stripe_customer_id == "cus_bluefin":
            raise RuntimeError("sk_test_SECRET boom")
        return real(stripe_customer_id)
    fake_stripe.customer_now = flaky
    fake_stripe.now = 5_000
    with caplog.at_level("WARNING"):
        assert run_metering_tick(db, fake_stripe, now=90_000).sent == 2
    assert "clock_gone" in caplog.text and "RuntimeError" in caplog.text and "SECRET" not in caplog.text
    assert {e["stripe_customer_id"] for e in fake_stripe.meter_events} == {"cus_lantern", "cus_northwind"}
    unclaimed = db.query(Call).filter(Call.meter_batch_id.is_(None)).all()
    assert len(unclaimed) == 2 and {c.end_customer_id for c in unclaimed} == {tenant.customers["bluefin"].id}

    fake_stripe.customer_now = real  # lookup fixed: next tick claims and sends them
    assert run_metering_tick(db, fake_stripe, now=90_060).sent == 1
    assert db.query(Call).filter(Call.meter_batch_id.is_(None)).count() == 0
    assert {e["stripe_customer_id"]: e["timestamp"] for e in fake_stripe.meter_events}["cus_bluefin"] == 5_000
    assert len(fake_stripe.meter_events) == 3


def test_clock_time_resolved_once_per_clock_outside_lock(db, tenant, fake_stripe, monkeypatch):
    for name in ("bluefin", "northwind"):
        tenant.customers[name].stripe_clock_id = "clock_demo"
    tenant.customers["lantern"].stripe_clock_id = "clock_other"
    db.commit()
    for name in ("bluefin", "lantern", "northwind"):
        add_calls(db, tenant.customers[name], minutes=10, cost_micros_per_min=45_000, calls=2)
    import app.metering as metering
    state = {"in_claim": False}
    real_claim = metering.claim_batches

    def spy_claim(*a, **k):
        state["in_claim"] = True
        try:
            return real_claim(*a, **k)
        finally:
            state["in_claim"] = False
    monkeypatch.setattr(metering, "claim_batches", spy_claim)
    real = fake_stripe.customer_now
    seen = []

    def watched(cid):
        seen.append(state["in_claim"] or db.in_transaction())
        return real(cid)
    fake_stripe.customer_now = watched
    assert run_metering_tick(db, fake_stripe, now=90_000).sent == 3
    assert seen == [False, False]  # one lookup per distinct clock, none inside the claim
    assert [n for n, _ in fake_stripe.calls].count("customer_now") == 2


def test_claim_without_clock_times_skips_clocked_customers(db, tenant):
    tenant.customers["bluefin"].stripe_clock_id = "clock_demo"
    db.commit()
    for name in ("bluefin", "lantern"):
        add_calls(db, tenant.customers[name], minutes=10, cost_micros_per_min=45_000, calls=2)
    for kwargs in ({}, {"clock_times": {}}):
        batches = claim_batches(db, now=1000, **kwargs)
        assert [(b.stripe_customer_id, b.meter_timestamp) for b in batches] in ([("cus_lantern", 1000)], [])
    assert db.query(MeterBatch).count() == 1
    unclaimed = db.query(Call).filter(Call.meter_batch_id.is_(None)).all()
    assert {c.end_customer_id for c in unclaimed} == {tenant.customers["bluefin"].id}


# --- per-tenant scoping (self-serve Task 9) ----------------------------------------------------------------------

ACME = "acme-legal-x7k2"
ACME_EVENT = "mp_usage_acme_legal_x7k2"


def _both(db, tenant, selfserve):
    add_calls(db, tenant.customers["bluefin"], minutes=30, cost_micros_per_min=125_000, calls=3)
    add_calls(db, selfserve.customer, minutes=12_500, cost_micros_per_min=10, calls=2)


def test_claim_batches_is_tenant_scoped(db, tenant, selfserve):
    _both(db, tenant, selfserve)
    batches = claim_batches(db, now=1000, tenant_id=ACME)
    assert [(b.tenant_id, b.stripe_customer_id, b.value) for b in batches] == [(ACME, "cus_acme1", 12_500)]
    assert db.query(Call).filter(Call.tenant_id == "aurva", Call.meter_batch_id.is_(None)).count() == 3
    assert claim_batches(db, now=1001, tenant_id=ACME) == []
    assert [b.tenant_id for b in claim_batches(db, now=1002, tenant_id="aurva")] == ["aurva"]


def test_send_due_batches_is_tenant_scoped(db, tenant, selfserve):
    _both(db, tenant, selfserve)
    claim_batches(db, now=1000)  # both tenants claimed (e.g. by the legacy single-gateway tick)
    acme_gw = FakeStripeGateway()
    report = send_due_batches(db, acme_gw, event_name=ACME_EVENT, now=1000, tenant_id=ACME)
    assert report == SendReport(sent=1, failed=0, dead=0)
    assert [(e["stripe_customer_id"], e["event_name"]) for e in acme_gw.meter_events] == [("cus_acme1", ACME_EVENT)]
    db.expire_all()
    assert {b.tenant_id: b.status for b in db.query(MeterBatch)} == {ACME: "sent", "aurva": "pending"}


def test_resolve_clock_times_is_tenant_scoped(db, tenant, selfserve):
    tenant.customers["bluefin"].stripe_clock_id = "clock_aurva"
    selfserve.customer.stripe_clock_id = "clock_acme"
    db.commit()
    _both(db, tenant, selfserve)
    acme_gw = FakeStripeGateway()
    acme_gw.now = 7_000
    assert resolve_clock_times(db, acme_gw, tenant_id=ACME) == {"clock_acme": 7_000}
    assert [k["stripe_customer_id"] for n, k in acme_gw.calls if n == "customer_now"] == ["cus_acme1"]


def test_run_metering_tick_for_one_tenant_uses_its_event_name_and_clock(db, tenant, selfserve, fake_stripe):
    selfserve.customer.stripe_clock_id = "clock_acme"
    db.commit()
    _both(db, tenant, selfserve)
    acme_gw = FakeStripeGateway()
    acme_gw.now = 7_000
    report = run_metering_tick(db, acme_gw, now=90_000, tenant_id=ACME, event_name=ACME_EVENT)
    assert report == SendReport(sent=1, failed=0, dead=0)
    assert acme_gw.meter_events == [{"event_name": ACME_EVENT, "stripe_customer_id": "cus_acme1", "value": 12_500,
                                     "identifier": acme_gw.meter_events[0]["identifier"], "timestamp": 7_000}]
    assert db.query(Call).filter(Call.tenant_id == "aurva", Call.meter_batch_id.is_(None)).count() == 3
    assert fake_stripe.calls == []  # nothing of Aurva's was touched


def test_run_metering_tick_without_event_name_uses_the_voice_meter(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    assert run_metering_tick(db, fake_stripe, now=1000, tenant_id="aurva").sent == 1
    assert {e["event_name"] for e in fake_stripe.meter_events} == {"voice_minutes"}


def test_tenant_scoped_tick_resends_a_claimed_batch_with_the_same_identifier(db, tenant, selfserve):
    """Exactly once per tenant: a batch claimed before a crash is resent with its identifier, never re-claimed."""
    _both(db, tenant, selfserve)
    [claimed] = claim_batches(db, now=100, tenant_id=ACME)  # worker "dies" here
    acme_gw = FakeStripeGateway()
    run_metering_tick(db, acme_gw, now=200, tenant_id=ACME, event_name=ACME_EVENT)
    assert [e["identifier"] for e in acme_gw.meter_events] == [claimed.identifier]
    assert db.query(MeterBatch).filter(MeterBatch.tenant_id == ACME).count() == 1
    # the retry of an event Stripe already has resolves as a duplicate (sent), and the value counts once
    db.get(MeterBatch, claimed.id).status = "pending"
    db.commit()
    assert run_metering_tick(db, acme_gw, now=300, tenant_id=ACME, event_name=ACME_EVENT).sent == 1
    assert len(acme_gw.meter_events) == 1


# --- revoked key (backend polish item 10) ------------------------------------------------------------------

import stripe  # noqa: E402

import app.metering as metering  # noqa: E402

MASKED = "Invalid API Key provided: sk_test_****abcd"


@pytest.fixture()
def no_key_memory(monkeypatch):
    monkeypatch.setattr(metering, "_key_rejected_logged", set())


@pytest.mark.parametrize("exc", [stripe.AuthenticationError(MASKED),
                                 stripe.PermissionError("The provided key 'rk_test_****abcd' does not have the "
                                                        "required permissions for this endpoint")])
def test_rejected_key_never_consumes_attempts(db, tenant, fake_stripe, no_key_memory, caplog, exc):
    add_calls(db, tenant.customers["bluefin"], minutes=7, cost_micros_per_min=125_000, calls=1)
    add_calls(db, tenant.customers["lantern"], minutes=5, cost_micros_per_min=45_000, calls=1)
    claim_batches(db, now=1000)
    with caplog.at_level("INFO", logger="app.metering"):
        for i in range(3):
            fake_stripe.fail_next["send_meter_event"] = exc
            report = send_due_batches(db, fake_stripe, event_name="voice_minutes", now=1000 + 2 * i)
            assert report == SendReport(sent=0, failed=1, dead=0)
    db.expire_all()
    batches = db.query(MeterBatch).all()
    assert {(b.status, b.attempts, b.next_attempt_at) for b in batches} == {("pending", 0, 1000)}  # still due
    assert all("sk_test" not in (b.last_error or "") and "rk_test" not in (b.last_error or "") for b in batches)
    failed = [b for b in batches if b.last_error]
    assert len(failed) == 1 and failed[0].last_error.startswith(f"{type(exc).__name__}: ")
    # one send per tick (the rest would fail the same way) and one log line for the whole outage
    assert sum(n == "send_meter_event" for n, _ in fake_stripe.calls) == 3
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1
    assert "_test_" not in caplog.text
    # the key works again: both batches go out on the next tick
    assert send_due_batches(db, fake_stripe, event_name="voice_minutes", now=1010).sent == 2


def test_rejected_key_never_reaches_the_dead_letter_audit(db, tenant, fake_stripe, no_key_memory):
    add_calls(db, tenant.customers["lantern"], minutes=5, cost_micros_per_min=45_000, calls=1)
    claim_batches(db, now=0)
    for attempt in range(1, MAX_ATTEMPTS + 3):
        fake_stripe.fail_next["send_meter_event"] = stripe.AuthenticationError(MASKED)
        send_due_batches(db, fake_stripe, event_name="voice_minutes", now=10_000 * attempt)
    assert db.query(MeterBatch).one().status == "pending"
    assert not db.query(AuditEvent).filter_by(action="meter.batch_dead").all()


def test_rejected_key_on_a_clock_lookup_is_logged_once(db, tenant, fake_stripe, no_key_memory, caplog):
    ec = tenant.customers["bluefin"]
    ec.stripe_clock_id = "clock_1"
    db.commit()
    add_calls(db, ec, minutes=7, cost_micros_per_min=125_000, calls=1)
    with caplog.at_level("INFO", logger="app.metering"):
        for _ in range(3):
            fake_stripe.fail_next["customer_now"] = stripe.AuthenticationError(MASKED)
            assert resolve_clock_times(db, fake_stripe) == {}
    assert len(caplog.records) == 1 and "_test_" not in caplog.text
