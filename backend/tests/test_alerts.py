import pytest

from app import alerts
from app.config import settings
from app.models import AuditEvent, EndCustomer
from app.webhooks import process_event
from tests.factories import ts
from tests.fakes import kwargs_of

NOW = ts("2026-12-15")
TID = "acme-legal-x7k2"


def _put(api, ec_id, threshold):
    api.login("finance@acme.example")
    return api.put(f"/api/v1/customers/{ec_id}/alert", json={"threshold_units": threshold})


def _trigger(db, fake, event_id="evt_alrt", customer="cus_acme1", value=5_000_120, alert_id="alrt_1", created=NOW,
             tenant_id=TID):
    ev = fake.add_event(event_id, "billing.alert.triggered", created,
                        {"customer": customer, "value": value, "alert": {"id": alert_id}, "created": created})
    return process_event(db, fake, ev, now=created, tenant_id=tenant_id)


def test_set_alert_creates_stripe_alert(api, growth, fake_stripe, db):
    ec_id = growth.customer.id
    r = _put(api, ec_id, 5_000_000)
    assert r.status_code == 200
    kw = kwargs_of(fake_stripe, "create_usage_alert")
    assert (kw["threshold"], kw["meter_id"], kw["stripe_customer_id"]) == (5_000_000, "mtr_acme", "cus_acme1")
    body = r.json()
    assert body == {"end_customer_id": ec_id, "threshold_units": 5_000_000, "stripe_alert_id": body["stripe_alert_id"]}
    assert body["stripe_alert_id"]
    db.expire_all()
    ec = db.get(EndCustomer, ec_id)
    assert ec.alert_threshold_units == 5_000_000 and ec.stripe_alert_id == body["stripe_alert_id"]
    assert db.query(AuditEvent).filter_by(action="usage.alert_set").count() == 1


def test_null_threshold_archives_alert(api, growth, fake_stripe, db):
    ec_id = growth.customer.id
    alert_id = _put(api, ec_id, 5_000_000).json()["stripe_alert_id"]
    r = _put(api, ec_id, None)
    assert r.status_code == 200 and r.json()["threshold_units"] is None and r.json()["stripe_alert_id"] is None
    assert kwargs_of(fake_stripe, "archive_alert") == {"alert_id": alert_id}
    db.expire_all()
    ec = db.get(EndCustomer, ec_id)
    assert ec.stripe_alert_id is None and ec.alert_threshold_units is None
    assert db.query(AuditEvent).filter_by(action="usage.alert_removed").count() == 1


def test_replacing_alert_archives_previous(api, growth, fake_stripe):
    ec_id = growth.customer.id
    first = _put(api, ec_id, 5_000_000).json()["stripe_alert_id"]
    second = _put(api, ec_id, 8_000_000).json()["stripe_alert_id"]
    assert first != second
    assert kwargs_of(fake_stripe, "archive_alert") == {"alert_id": first}
    assert [c for c, _ in fake_stripe.calls].count("create_usage_alert") == 2


def test_threshold_must_be_positive(api, growth):
    assert _put(api, growth.customer.id, 0).status_code == 422


def test_triggered_event_surfaces_banner(api, growth, fake_stripe, db):
    _put(api, growth.customer.id, 5_000_000)
    assert _trigger(db, fake_stripe) == "alert"
    alerts_ = api.get("/api/v1/margin/customers").json()["alerts"]
    assert alerts_[0]["message"] == "Acme Client One passed 5,000,000 tokens this period"
    assert alerts_[0]["value"] == 5_000_120 and alerts_[0]["end_customer_id"] == growth.customer.id
    assert db.query(AuditEvent).filter_by(action="usage.alert_triggered").count() == 1


def test_trigger_for_unknown_customer_ignored(db, growth, fake_stripe):
    assert _trigger(db, fake_stripe, customer="cus_nobody") == "ignored"
    assert db.query(AuditEvent).filter_by(action="usage.alert_triggered").count() == 0


def test_trigger_for_other_tenant_customer_ignored_by_handler(db, growth, fake_stripe):
    ev = {"type": "billing.alert.triggered", "created": NOW,
          "data": {"object": {"customer": "cus_acme1", "value": 1, "alert": {"id": "a"}}}}
    assert alerts.on_alert_triggered(db, ev, tenant_id="someone-else") == "ignored"


def test_trigger_from_previous_period_not_shown(api, growth, fake_stripe, db):
    _put(api, growth.customer.id, 5_000_000)
    _trigger(db, fake_stripe, created=growth.customer.period_start - 86_400)
    assert api.get("/api/v1/margin/customers").json()["alerts"] == []


def test_alert_requires_finance_admin_and_flag(api, growth, tenant, monkeypatch):
    api.login("sales@aurva.example")  # deal_desk
    r = api.put(f"/api/v1/customers/{growth.customer.id}/alert", json={"threshold_units": 10})
    assert r.status_code == 403
    api.login("finance@acme.example")
    monkeypatch.setattr(settings, "feature_usage_alerts", False)
    r = api.put(f"/api/v1/customers/{growth.customer.id}/alert", json={"threshold_units": 10})
    assert r.status_code == 404
    assert api.get("/api/v1/margin/customers").json()["alerts"] == []
