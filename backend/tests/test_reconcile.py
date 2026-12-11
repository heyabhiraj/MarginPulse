from datetime import datetime, timedelta, timezone

import pytest

from app import demo, reconcile
from app.audit import record_audit
from app.config import settings
from app.models import AuditEvent
from app.stripe_gateway import MeterEventNotCancellable
from tests.factories import ts

NOTE = "Stripe takes about 90 seconds to reflect a cancellation."


def _inject(db, fake, tenant, name="bluefin", minutes=20):
    return demo.inject_duplicate(db, fake, tenant_id="aurva", end_customer_id=tenant.customers[name].id,
                                 minutes=minutes, now=fake.now)


def _row(api, ref="cc_bluefin"):
    body = api.get("/api/v1/usage/reconcile").json()
    assert body["note"] == NOTE
    return {r["external_ref"]: r for r in body["customers"]}[ref]


def test_reconcile_lists_injected_identifier_as_cancellable(api, tenant, fake_stripe, db):
    ident = _inject(db, fake_stripe, tenant)
    api.login("finance@aurva.example")
    row = _row(api)
    assert row["surplus_units"] == 20 and row["cancellable"] == [{"identifier": ident, "units": 20}]
    assert row["cancel_allowed"] is True and row["reason"] is None
    assert row["end_customer_id"] == tenant.customers["bluefin"].id


def test_cancel_sends_adjustment_and_audits(api, tenant, fake_stripe, db):
    ident = _inject(db, fake_stripe, tenant)
    api.login("finance@aurva.example")
    r = api.post("/api/v1/usage/cancel-at-source",
                 json={"end_customer_id": tenant.customers["bluefin"].id, "identifiers": [ident]})
    assert r.status_code == 200 and r.json() == {"cancelled": [ident]}
    assert fake_stripe.adjustments == [{"event_name": "voice_minutes", "identifier": ident}]
    ev = db.query(AuditEvent).filter_by(action="usage.cancelled_at_source").one()
    assert ev.details_json == {"identifier": ident, "units": 20} or '"units":20' in str(ev.details_json)
    row = _row(api)
    assert row["surplus_units"] == 0 and row["cancellable"] == []
    # the demo sync stays consistent: the cancelled units no longer count as expected
    sync = {r["external_ref"]: r for r in demo.stripe_sync(db, fake_stripe, tenant_id="aurva", now=fake_stripe.now + 3600)}
    assert sync["cc_bluefin"]["ok"] is True


def test_cancel_refused_after_period_close(api, tenant, fake_stripe, db):
    ident = _inject(db, fake_stripe, tenant)
    fake_stripe.now = ts("2027-01-11")
    api.login("finance@aurva.example")
    assert _row(api)["cancel_allowed"] is False
    r = api.post("/api/v1/usage/cancel-at-source",
                 json={"end_customer_id": tenant.customers["bluefin"].id, "identifiers": [ident]})
    assert r.status_code == 409
    assert r.json()["error"]["message"] == "The period has closed. Use an invoice correction instead."
    assert fake_stripe.adjustments == []


def test_cancel_refused_after_24_hours(api, tenant, fake_stripe, db, monkeypatch):
    ident = _inject(db, fake_stripe, tenant)
    monkeypatch.setattr(reconcile, "_wall_now", lambda: datetime.now(timezone.utc) + timedelta(hours=25))
    api.login("finance@aurva.example")
    r = api.post("/api/v1/usage/cancel-at-source",
                 json={"end_customer_id": tenant.customers["bluefin"].id, "identifiers": [ident]})
    assert r.status_code == 409
    assert r.json()["error"]["message"] == "Stripe only cancels usage within 24 hours. Use an invoice correction instead."
    assert fake_stripe.adjustments == []


def test_unknown_identifier_refused(api, tenant, fake_stripe):
    api.login("finance@aurva.example")
    r = api.post("/api/v1/usage/cancel-at-source",
                 json={"end_customer_id": tenant.customers["bluefin"].id, "identifiers": ["mp-inject-nope"]})
    assert r.status_code == 409
    assert r.json()["error"]["message"] == "Only identifiers MarginPulse recorded can be cancelled."
    assert fake_stripe.adjustments == []


def test_selfserve_uses_its_meter_event_name(api, selfserve, fake_stripe, db):
    cust = selfserve.customer
    fake_stripe.send_meter_event(event_name="mp_usage_acme_legal_x7k2", stripe_customer_id=cust.stripe_customer_id,
                                 value=5, identifier="acme-dup-1", timestamp=fake_stripe.now)
    record_audit(db, tenant_id=selfserve.tenant_id, actor="x", actor_kind="user", action="demo.injected_duplicate",
                 subject_type="end_customer", subject_id=cust.id,
                 details={"minutes": 5, "identifier": "acme-dup-1", "timestamp": fake_stripe.now})
    db.commit()
    api.login("finance@acme.example")
    r = api.post("/api/v1/usage/cancel-at-source", json={"end_customer_id": cust.id, "identifiers": ["acme-dup-1"]})
    assert r.status_code == 200
    assert fake_stripe.adjustments == [{"event_name": "mp_usage_acme_legal_x7k2", "identifier": "acme-dup-1"}]


def test_feature_flag_off_returns_404(api, tenant, monkeypatch):
    monkeypatch.setattr(settings, "feature_cancel_at_source", False)
    api.login("finance@aurva.example")
    assert api.get("/api/v1/usage/reconcile").status_code == 404
    r = api.post("/api/v1/usage/cancel-at-source", json={"end_customer_id": "x", "identifiers": ["y"]})
    assert r.status_code == 404


def test_cancel_is_tenant_scoped(api, tenant, selfserve, fake_stripe, db):
    ident = _inject(db, fake_stripe, tenant)
    api.login("finance@acme.example")
    r = api.post("/api/v1/usage/cancel-at-source",
                 json={"end_customer_id": tenant.customers["bluefin"].id, "identifiers": [ident]})
    assert r.status_code == 404
    assert fake_stripe.adjustments == []


def test_non_finance_forbidden(api, tenant):
    api.login("sales@aurva.example")
    assert api.get("/api/v1/usage/reconcile").status_code == 403


def _cancel(api, tenant, identifiers):
    return api.post("/api/v1/usage/cancel-at-source",
                    json={"end_customer_id": tenant.customers["bluefin"].id, "identifiers": identifiers})


class _FailSecondCancel:
    """Lets the first cancel through, then fails the next one with `exc`."""

    def __init__(self, fake, exc):
        self.fake, self.exc, self.n = fake, exc, 0
        self.real = fake.cancel_meter_event

    def __call__(self, **kwargs):
        self.n += 1
        if self.n == 2:
            self.fake.calls.append(("cancel_meter_event", kwargs))
            raise self.exc
        return self.real(**kwargs)


def test_mid_loop_failure_keeps_the_cancels_already_made_audited(api, tenant, fake_stripe, db, monkeypatch):
    first, second = _inject(db, fake_stripe, tenant), _inject(db, fake_stripe, tenant, minutes=7)
    monkeypatch.setattr(fake_stripe, "cancel_meter_event", _FailSecondCancel(fake_stripe, RuntimeError("network down")))
    api.login("finance@aurva.example")
    with pytest.raises(RuntimeError):
        _cancel(api, tenant, [first, second])
    db.expire_all()
    audited = [e.details_json for e in db.query(AuditEvent).filter_by(action="usage.cancelled_at_source")]
    assert len(audited) == 1 and first in str(audited[0])  # Stripe cancelled `first`: the audit says so
    assert fake_stripe.adjustments == [{"event_name": "voice_minutes", "identifier": first}]
    row = _row(api)
    assert row["cancellable"] == [{"identifier": second, "units": 7}]  # only the one Stripe still holds


STALE = "Stripe no longer accepts a cancel for this event (older than 24 hours or already cancelled)."


def test_stale_identifier_at_stripe_answers_409(api, tenant, fake_stripe, db):
    ident = _inject(db, fake_stripe, tenant)
    fake_stripe.fail_next["cancel_meter_event"] = MeterEventNotCancellable()
    api.login("finance@aurva.example")
    r = _cancel(api, tenant, [ident])
    assert r.status_code == 409 and r.json()["error"]["message"] == STALE
    assert not db.query(AuditEvent).filter_by(action="usage.cancelled_at_source").all()


def test_stale_second_identifier_keeps_the_first_cancel(api, tenant, fake_stripe, db, monkeypatch):
    first, second = _inject(db, fake_stripe, tenant), _inject(db, fake_stripe, tenant, minutes=7)
    monkeypatch.setattr(fake_stripe, "cancel_meter_event",
                        _FailSecondCancel(fake_stripe, MeterEventNotCancellable()))
    api.login("finance@aurva.example")
    r = _cancel(api, tenant, [first, second])
    assert r.status_code == 409 and r.json()["error"]["message"] == STALE
    db.expire_all()
    audited = [str(e.details_json) for e in db.query(AuditEvent).filter_by(action="usage.cancelled_at_source")]
    assert len(audited) == 1 and first in audited[0]
