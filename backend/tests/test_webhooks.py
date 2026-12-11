import json

import pytest
from sqlalchemy import func, select

from app.models import AuditEvent, BillingEvent, EndCustomer, InvoiceVerification, MarginPolicy
from app.webhooks import handle_event
from tests.factories import add_calls, ts

P0, P1 = ts("2026-12-10"), ts("2027-01-10")


def test_invoice_created_for_unknown_customer_is_ignored(db, tenant, fake_stripe):
    fake_stripe.add_draft_invoice("in_x", "cus_stranger", 10, 120, ts("2026-12-10"), ts("2027-01-10"))
    assert handle_event(db, fake_stripe, {"type": "invoice.created", "data": {"object": {"id": "in_x", "customer": "cus_stranger"}}}, now=0) == "ignored"
    assert not any(n == "hold_invoice" for n, _ in fake_stripe.calls)


def test_checkout_completed_onboards_once(db, tenant, fake_stripe):
    fake_stripe.add_subscription("sub_h", "cus_harbor", ["price_platform", "price_std"], ts("2026-12-12"), ts("2027-01-12"))
    event = {"type": "checkout.session.completed", "data": {"object": {"customer": "cus_harbor", "subscription": "sub_h",
             "metadata": {"tenant_id": "aurva", "external_ref": "cc_harbor", "name": "Harbor Telecare", "country": "GB"}}}}
    assert handle_event(db, fake_stripe, event, now=0) == "onboarded"
    handle_event(db, fake_stripe, event, now=1)
    rows = db.query(EndCustomer).filter_by(external_ref="cc_harbor").all()
    assert len(rows) == 1 and rows[0].plan_key == "standard" and rows[0].period_end == ts("2027-01-12")


def test_subscription_period_read_from_items(db, tenant, fake_stripe):
    fake_stripe.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], ts("2027-01-10"), ts("2027-02-10"))
    event = {"type": "customer.subscription.updated", "data": {"object": {"id": "sub_bluefin", "customer": "cus_bluefin", "status": "active",
             "items": {"data": [{"current_period_start": ts("2027-01-10"), "current_period_end": ts("2027-02-10"), "price": {"id": "price_std"}}]}}}}
    handle_event(db, fake_stripe, event, now=0)
    assert tenant.customers["bluefin"].period_end == ts("2027-02-10")


def test_invoice_routes_role_gated(api, tenant):
    api.login("sales@aurva.example")
    assert api.post("/api/v1/invoices/in_b/correct").status_code == 403


def test_out_of_order_subscription_event_does_not_regress_period(db, tenant, fake_stripe):
    fake_stripe.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], ts("2027-01-10"), ts("2027-02-10"))
    stale = {"type": "customer.subscription.updated", "data": {"object": {"id": "sub_bluefin", "customer": "cus_bluefin", "status": "active",
             "items": {"data": [{"current_period_start": ts("2026-12-10"), "current_period_end": ts("2027-01-10")}]}}}}
    assert handle_event(db, fake_stripe, stale, now=0) == "subscription"
    ec = tenant.customers["bluefin"]
    assert ec.period_start == ts("2027-01-10") and ec.period_end == ts("2027-02-10")


def test_end_customer_subscription_event_does_not_touch_tenant_billing(db, tenant, fake_stripe):
    from app.models import TenantBilling
    fake_stripe.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], ts("2027-01-10"), ts("2027-02-10"))
    event = {"type": "customer.subscription.updated", "data": {"object": {"id": "sub_bluefin", "customer": "cus_bluefin", "status": "active"}}}
    handle_event(db, fake_stripe, event, now=0)
    assert db.query(TenantBilling).count() == 0


# --- beyond the brief -------------------------------------------------------------------------------------

def _held(db, tenant, fake_stripe, invoice_id="in_b", name="bluefin"):
    add_calls(db, tenant.customers[name], minutes=40_120, cost_micros_per_min=125_000, calls=10,
              batch_status="sent", meter_timestamp=P0 + 3600)
    fake_stripe.add_draft_invoice(invoice_id, f"cus_{name}", 40_140, 421_400, P0, P1)
    event = {"type": "invoice.created", "data": {"object": {"id": invoice_id, "customer": f"cus_{name}"}}}
    assert handle_event(db, fake_stripe, event, now=P1 + 600) == "verification"
    assert db.get(InvoiceVerification, invoice_id).status == "held"


def test_checkout_without_metadata_is_ignored(db, tenant, fake_stripe):
    event = {"type": "checkout.session.completed", "data": {"object": {"customer": "cus_z", "subscription": "sub_z", "metadata": {}}}}
    assert handle_event(db, fake_stripe, event, now=0) == "ignored"


def test_onboarding_is_audited_as_system(db, tenant, fake_stripe):
    fake_stripe.add_subscription("sub_h", "cus_harbor", ["price_platform", "price_prem"], ts("2026-12-12"), ts("2027-01-12"))
    event = {"type": "checkout.session.completed", "data": {"object": {"customer": "cus_harbor", "subscription": "sub_h",
             "metadata": {"tenant_id": "aurva", "external_ref": "cc_harbor", "name": "Harbor", "country": "GB"}}}}
    handle_event(db, fake_stripe, event, now=0)
    handle_event(db, fake_stripe, event, now=1)
    audits = db.query(AuditEvent).filter_by(action="customer.onboarded").all()
    assert len(audits) == 1 and audits[0].actor == "stripe" and audits[0].actor_kind == "system"
    assert db.query(EndCustomer).filter_by(external_ref="cc_harbor").one().plan_key == "premium"


def test_paid_and_failed_events(db, tenant, fake_stripe):
    _held(db, tenant, fake_stripe)
    fake_stripe.invoices["in_b"] = fake_stripe.invoices["in_b"].__class__(
        **{**fake_stripe.invoices["in_b"].__dict__, "status": "paid", "card_last4": "4242"})
    assert handle_event(db, fake_stripe, {"type": "invoice.paid", "data": {"object": {"id": "in_b"}}}, now=0) == "paid"
    assert db.get(InvoiceVerification, "in_b").card_last4 == "4242"
    assert handle_event(db, fake_stripe, {"type": "invoice.paid", "data": {"object": {"id": "in_nope"}}}, now=0) == "ignored"
    assert handle_event(db, fake_stripe, {"type": "invoice.payment_failed", "data": {"object": {"id": "in_nope"}}}, now=0) == "ignored"


def test_invoice_list_and_tenant_isolation(api, db, tenant, fake_stripe):
    _held(db, tenant, fake_stripe)
    other = EndCustomer(tenant_id="other", external_ref="cc_o", name="Other Co", country="US", plan_key="standard",
                        stripe_customer_id="cus_o", stripe_subscription_id="sub_o", period_start=P0, period_end=P1)
    db.add(other)
    db.commit()
    db.add(InvoiceVerification(stripe_invoice_id="in_o", tenant_id="other", end_customer_id=other.id,
                               period_start=P0, period_end=P1, status="held"))
    db.commit()
    api.login("finance@aurva.example")
    body = api.get("/api/v1/invoices").json()
    assert body["held_count"] == 1 and [i["stripe_invoice_id"] for i in body["items"]] == ["in_b"]
    item = body["items"][0]
    assert item["customer"] == "Bluefin Health" and item["period_start"] == P0 and isinstance(item["first_seen_at"], str)
    for path in ("recheck", "correct"):
        assert api.post(f"/api/v1/invoices/in_o/{path}").status_code == 404
    assert api.post("/api/v1/invoices/in_o/release", json={"reason": "long enough reason"}).status_code == 404
    assert api.post("/api/v1/invoices/in_missing/correct").status_code == 404


def test_release_via_api_pays_held_invoice(api, db, tenant, fake_stripe):
    _held(db, tenant, fake_stripe)
    api.login("finance@aurva.example")
    assert api.post("/api/v1/invoices/in_b/release", json={"reason": "short"}).status_code == 409
    r = api.post("/api/v1/invoices/in_b/release", json={"reason": "Customer approved overage"})
    assert r.status_code == 200 and r.json()["status"] == "paid"
    assert api.post("/api/v1/invoices/in_b/release", json={"reason": "Customer approved overage"}).status_code == 409


def test_recheck_via_api(api, db, tenant, fake_stripe):
    _held(db, tenant, fake_stripe)
    api.login("sales@aurva.example")
    assert api.post("/api/v1/invoices/in_b/recheck").status_code == 200


def test_audit_kind_filter_and_verify(api, db, tenant, fake_stripe):
    _held(db, tenant, fake_stripe)
    api.login("finance@aurva.example")
    api.post("/api/v1/invoices/in_b/release", json={"reason": "Customer approved overage"})
    items = api.get("/api/v1/audit?kind=invoices").json()["items"]
    assert items and all(i["action"].startswith("invoice.") for i in items)
    assert items[0]["id"] > items[-1]["id"] and isinstance(items[0]["details"], dict) and items[0]["created_at"]
    assert api.get("/api/v1/audit?kind=decisions").json()["items"] == []
    assert len(api.get("/api/v1/audit?limit=1").json()["items"]) == 1
    assert api.get("/api/v1/audit?kind=bogus").status_code == 422
    assert api.get("/api/v1/audit?limit=501").status_code == 422
    verify = api.get("/api/v1/audit/verify").json()
    assert verify["audit"]["ok"] is True and verify["audit"]["length"] >= 3
    # add_calls inserts rows without chain hashes, so the calls chain must report them as broken
    assert verify["calls"]["ok"] is False and verify["calls"]["broken_at_id"] and verify["calls"]["reason"]


@pytest.fixture()
def webhook_env(api, monkeypatch):
    import stripe
    from app.config import settings
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_test")
    holder = {}
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda *a: holder["event"])
    return holder


def test_failing_handler_returns_500_and_retry_is_processed(api, db, db_engine, webhook_env, monkeypatch):
    webhook_env["event"] = {"id": "evt_1", "type": "invoice.created", "data": {"object": {"id": "in_1", "customer": "cus_x"}}}
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("stripe down")

    monkeypatch.setattr("app.webhooks.handle_event", boom)
    from fastapi.testclient import TestClient
    client = TestClient(api.app, raise_server_exceptions=False, client=("hook-test", 1))
    r = client.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}")
    assert r.status_code == 500
    assert db.scalar(select(func.count()).select_from(BillingEvent)) == 0
    monkeypatch.setattr("app.webhooks.handle_event", lambda *a, **k: calls.append(2) or "ignored")
    r = client.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}")
    assert r.status_code == 200 and r.json()["duplicate"] is False and calls == [1, 2]
    assert db.scalar(select(func.count()).select_from(BillingEvent)) == 1


def test_webhook_basil_period_end_updates_legacy_billing(api, db, tenant, webhook_env, fake_stripe):
    fake_stripe.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], P1, ts("2027-02-10"))
    from datetime import datetime, timezone
    from app.models import TenantBilling
    webhook_env["event"] = {"id": "evt_s", "type": "customer.subscription.updated", "data": {"object": {
        "id": "sub_bluefin", "customer": "cus_bluefin", "status": "active", "metadata": {"customer_id": "aurva"},
        "items": {"data": [{"current_period_start": P1, "current_period_end": ts("2027-02-10")}]}}}}
    r = api.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}")
    assert r.status_code == 200
    db.expire_all()
    assert db.get(TenantBilling, "aurva").current_period_end.replace(tzinfo=timezone.utc) == datetime.fromtimestamp(ts("2027-02-10"), timezone.utc)
    assert db.query(EndCustomer).filter_by(external_ref="cc_bluefin").one().period_end == ts("2027-02-10")


def test_legacy_subscription_created_still_updates_tenant_billing(api, db, tenant, webhook_env):
    from datetime import datetime, timezone
    from app.models import TenantBilling
    webhook_env["event"] = {"id": "evt_c", "type": "customer.subscription.created", "data": {"object": {
        "id": "sub_self", "customer": "cus_self", "status": "active", "current_period_end": 2_000_000_000,
        "metadata": {"customer_id": "aurva"}}}}
    assert api.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}").status_code == 200
    db.expire_all()
    state = db.get(TenantBilling, "aurva")
    assert state.stripe_subscription_id == "sub_self" and state.subscription_status == "active"
    assert state.current_period_end.replace(tzinfo=timezone.utc) == datetime.fromtimestamp(2_000_000_000, timezone.utc)
