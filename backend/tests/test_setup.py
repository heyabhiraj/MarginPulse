from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import settings
from app.gateways import get_optional_gateway
from app.main import app
from app.models import AuditEvent, BillingEvent, EndCustomer, MarginPolicy, MeterBatch


def _checks(api):
    body = api.get("/api/v1/setup/status").json()
    return {c["key"]: c for c in body["checks"]}, body


def test_status_reports_waiting_for_first_call(api, tenant):
    api.login("finance@aurva.example")
    checks = {c["key"]: c for c in api.get("/api/v1/setup/status").json()["checks"]}
    assert checks["first_call"] == {"key": "first_call", "ok": False, "detail": "Waiting for your first call…"}


def test_status_check_order_and_ok_details(api, tenant, db, monkeypatch):
    policy = db.get(MarginPolicy, "aurva")
    policy.first_call_at = datetime(2026, 12, 20, tzinfo=timezone.utc) - timedelta(seconds=90)
    policy.created_at = policy.first_call_at - timedelta(seconds=300)
    db.add(BillingEvent(stripe_event_id="evt_1", event_type="x", status="processed",
                        created_at=datetime(2026, 12, 20, tzinfo=timezone.utc) - timedelta(seconds=30)))
    db.commit()
    api.login("sales@aurva.example")
    checks, body = _checks(api)
    assert list(checks) == ["stripe", "meter", "plans", "first_call", "webhooks", "meter_delivery"]
    assert checks["stripe"] == {"key": "stripe", "ok": True, "detail": "Test mode · acct_test"}
    assert checks["meter"]["detail"] == "Meter voice_minutes connected"
    assert checks["plans"] == {"key": "plans", "ok": True, "detail": "Standard, Premium synced"}
    assert checks["first_call"]["detail"] == "First call received 90s ago"
    assert checks["webhooks"] == {"key": "webhooks", "ok": True, "detail": "Last Stripe event 30s ago"}
    assert checks["meter_delivery"] == {"key": "meter_delivery", "ok": True, "detail": "All usage delivered to Stripe"}
    assert body["mode"] == "enforce" and body["time_to_first_call_seconds"] == 300
    assert body["policy"] == {"floor_bps": 2500, "notice_days": 14, "default_cost_micros_per_min": 60000,
                              "min_basis_minutes": 500}


def test_status_when_stripe_not_configured(api, tenant, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_optional_gateway, lambda: None)
    api.login("finance@aurva.example")
    resp = api.get("/api/v1/setup/status")
    assert resp.status_code == 200
    stripe = resp.json()["checks"][0]
    assert stripe == {"key": "stripe", "ok": False, "detail": "Add STRIPE_SECRET_KEY to .env"}


def test_status_stripe_rejected_key_hides_error(api, tenant, fake_stripe, monkeypatch):
    fake_stripe.fail_next["account_summary"] = RuntimeError("Invalid API Key sk_test_secret_value")
    api.login("finance@aurva.example")
    resp = api.get("/api/v1/setup/status")
    assert resp.json()["checks"][0] == {"key": "stripe", "ok": False,
                                        "detail": "Stripe rejected the key — check STRIPE_SECRET_KEY"}
    assert "sk_test" not in resp.text


def _summary_calls(fake):
    return sum(n == "account_summary" for n, _ in fake.calls)


def test_status_polls_stripe_at_most_once_a_minute(api, tenant, fake_stripe, monkeypatch):
    # The setup page polls every 3 s: the Stripe check is cached per tenant and gateway for 60 s.
    from app.routers import setup as setup_router
    from tests.fakes import FakeStripeGateway

    clock = [10_000.0]
    monkeypatch.setattr(setup_router, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(setup_router, "_stripe_checks", {})
    api.login("finance@aurva.example")
    first, _ = _checks(api)
    clock[0] += 59
    second, _ = _checks(api)
    assert _summary_calls(fake_stripe) == 1 and first["stripe"] == second["stripe"]
    assert first["stripe"]["detail"] == "Test mode · acct_test"
    clock[0] += 2  # 61 s after the first call
    _checks(api)
    assert _summary_calls(fake_stripe) == 2
    # a new key (a new gateway) is checked at once
    other = FakeStripeGateway()
    other.account = {"id": "acct_other", "name": None, "livemode": False}
    monkeypatch.setitem(app.dependency_overrides, get_optional_gateway, lambda: other)
    assert _checks(api)[0]["stripe"]["detail"] == "Test mode · acct_other"
    assert _summary_calls(other) == 1


def test_status_failures_and_stale_webhooks(api, tenant, db):
    policy = db.get(MarginPolicy, "aurva")
    policy.stripe_meter_id = None
    db.add(BillingEvent(stripe_event_id="evt_old", event_type="x", status="processed",
                        created_at=datetime(2026, 12, 20, tzinfo=timezone.utc) - timedelta(days=2)))
    db.add(MeterBatch(tenant_id="aurva", end_customer_id=tenant.customers["bluefin"].id,
                      stripe_customer_id="cus_bluefin", value=5, identifier="b1", meter_timestamp=1, status="dead"))
    db.commit()
    api.login("finance@aurva.example")
    checks, _ = _checks(api)
    assert checks["meter"] == {"key": "meter", "ok": False,
                               "detail": "Meter voice_minutes not found — run make stripe-bootstrap"}
    assert checks["webhooks"]["ok"] is False
    assert checks["meter_delivery"] == {"key": "meter_delivery", "ok": False,
                                        "detail": "1 meter batches failed — check Stripe key"}


def test_webhooks_detail_when_no_events(api, tenant):
    api.login("finance@aurva.example")
    checks, _ = _checks(api)
    assert checks["webhooks"] == {"key": "webhooks", "ok": False, "detail": "No Stripe events yet — run make webhooks"}


def test_mode_change_is_finance_only_and_audited(api, tenant, db):
    api.login("sales@aurva.example")
    assert api.put("/api/v1/setup/mode", json={"mode": "shadow"}).status_code == 403
    api.login("finance@aurva.example")
    assert api.put("/api/v1/setup/mode", json={"mode": "shadow"}).json()["mode"] == "shadow"
    assert db.query(AuditEvent).filter_by(action="policy.mode_changed").count() == 1


def test_mode_audit_payload_and_validation(api, tenant, db):
    import json
    api.login("finance@aurva.example")
    assert api.put("/api/v1/setup/mode", json={"mode": "chaos"}).status_code == 422
    api.put("/api/v1/setup/mode", json={"mode": "shadow"})
    event = db.query(AuditEvent).filter_by(action="policy.mode_changed").one()
    assert json.loads(event.details_json) == {"from": "enforce", "to": "shadow"}
    assert event.actor == "finance@aurva.example"
    assert api.get("/api/v1/setup/status").json()["mode"] == "shadow"


def test_checkout_link_carries_metadata(api, tenant, fake_stripe):
    api.login("sales@aurva.example")
    url = api.post("/api/v1/setup/checkout-link", json={"name": "Harbor Telecare", "country": "GB", "external_ref": "cc_harbor"}).json()["url"]
    kwargs = [k for n, k in fake_stripe.calls if n == "create_checkout_session"][0]
    assert url.startswith("https://") and kwargs["metadata"] == {"tenant_id": "aurva", "external_ref": "cc_harbor", "name": "Harbor Telecare", "country": "GB"}
    assert kwargs["price_ids"] == ["price_platform", "price_std"] and kwargs["metered_price_ids"] == ["price_std"]


def test_checkout_link_urls_and_audit(api, tenant, db, fake_stripe):
    api.login("sales@aurva.example")
    api.post("/api/v1/setup/checkout-link", json={"name": "Harbor", "country": "gb", "external_ref": "cc_harbor"})
    kwargs = [k for n, k in fake_stripe.calls if n == "create_checkout_session"][0]
    origin = settings.dashboard_origin.rstrip("/")
    assert kwargs["success_url"] == f"{origin}/dashboard?checkout=success"
    assert kwargs["cancel_url"] == f"{origin}/dashboard/setup?checkout=cancelled"
    assert kwargs["metadata"]["country"] == "GB"
    assert db.query(AuditEvent).filter_by(action="checkout.link_created").count() == 1


def test_checkout_link_conflict_and_validation(api, tenant, fake_stripe):
    api.login("sales@aurva.example")
    dup = api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "US", "external_ref": "cc_bluefin"})
    assert dup.status_code == 409
    assert not [n for n, _ in fake_stripe.calls if n == "create_checkout_session"]
    assert api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "USA", "external_ref": "a"}).status_code == 422
    assert api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "US", "external_ref": ""}).status_code == 422


def test_checkout_link_gateway_error_is_502(api, tenant, fake_stripe):
    fake_stripe.fail_next["create_checkout_session"] = RuntimeError("boom sk_live_x")
    api.login("sales@aurva.example")
    resp = api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "US", "external_ref": "cc_new"})
    assert resp.status_code == 502 and resp.json()["error"]["message"] == "Stripe could not create the Checkout session"


def test_sync_stripe_imports_once(api, tenant, db, fake_stripe):
    fake_stripe.add_subscription("sub_new", "cus_new", ["price_platform", "price_prem"], 1000, 2000)
    fake_stripe.add_subscription("sub_new2", "cus_new2", ["price_platform", "price_std"], 1000, 2000)
    fake_stripe.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], 1000, 2000)  # already linked
    api.login("sales@aurva.example")
    assert api.post("/api/v1/setup/sync-stripe").status_code == 403
    api.login("finance@aurva.example")
    assert api.post("/api/v1/setup/sync-stripe").json() == {"imported": 2}
    assert api.post("/api/v1/setup/sync-stripe").json() == {"imported": 0}
    row = db.scalar(select(EndCustomer).where(EndCustomer.stripe_customer_id == "cus_new"))
    assert (row.external_ref, row.name, row.country, row.plan_key) == ("cus_new", "cus_new", "ZZ", "premium")
    assert (row.stripe_subscription_id, row.period_start, row.period_end) == ("sub_new", 1000, 2000)
    assert db.query(AuditEvent).filter_by(action="customer.imported").count() == 2


def test_sync_skips_customer_linked_to_another_tenant(api, tenant, db, fake_stripe):
    db.add(EndCustomer(tenant_id="other", external_ref="cc_x", name="X", country="US", plan_key="standard",
                       stripe_customer_id="cus_foreign", stripe_subscription_id="sub_foreign",
                       period_start=1, period_end=2))
    db.commit()
    fake_stripe.add_subscription("sub_foreign", "cus_foreign", ["price_std"], 1000, 2000)
    api.login("finance@aurva.example")
    assert api.post("/api/v1/setup/sync-stripe").json() == {"imported": 0}
