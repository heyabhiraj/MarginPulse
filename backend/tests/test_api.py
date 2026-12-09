import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.billing import flush_meter_outbox, hash_api_key
from app.database import Base, get_db
from app.main import app, increment_rate_limit_bucket
from app.models import APIKey, BillingEvent, DashboardUser, MeterOutbox, StripeCustomer, TenantBilling, UsageEvent
from app.security import hash_password

API_KEY = "test-api-key-for-tests"
CSV = b"""customer_id,customer_name,revenue,infrastructure_cost,ai_api_cost,storage_cost,processing_cost,usage_units
c1,Acme,100,10,20,5,5,10
"""


@pytest.fixture()
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    test_session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with test_session() as db:
        db.add(APIKey(customer_id="tenant-a", key_hash=hash_api_key(API_KEY)))
        db.add(DashboardUser(customer_id="tenant-a", email="owner@test.example", password_hash=hash_password("test-password")))
        db.commit()

    def override_db():
        with test_session() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    with TestClient(app, client=(f"test-{uuid4()}", 1234)) as test_client:
        yield test_client, test_session
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def headers(key="analysis-1"):
    return {"X-API-Key": API_KEY, "Idempotency-Key": key}


def test_analysis_is_billed_once_for_retries(client):
    test_client, test_session = client
    first = test_client.post("/api/v1/analyze/customers", headers=headers(), files={"file": ("customers.csv", CSV, "text/csv")})
    retry = test_client.post("/api/v1/analyze/customers", headers=headers(), files={"file": ("customers.csv", CSV, "text/csv")})

    assert first.status_code == 200
    assert retry.status_code == 200
    assert first.json()["summary"]["contribution_margin"] == 60
    assert first.json()["analysis_id"] == retry.json()["analysis_id"]
    assert retry.json()["duplicate"] is True
    with test_session() as db:
        assert db.scalar(select(func.count()).select_from(UsageEvent)) == 1
        assert db.scalar(select(UsageEvent.quantity)) == 1
        assert db.scalar(select(func.count()).select_from(MeterOutbox)) == 1


def test_failed_csv_does_not_create_billable_usage(client):
    test_client, test_session = client
    response = test_client.post(
        "/api/v1/analyze/customers", headers=headers("bad-csv"),
        files={"file": ("bad.csv", b"customer_id,revenue\nc1,100\n", "text/csv")},
    )
    assert response.status_code == 422
    with test_session() as db:
        assert db.scalar(select(func.count()).select_from(UsageEvent)) == 0
        assert db.scalar(select(func.count()).select_from(MeterOutbox)) == 0


def test_uploaded_analysis_preserves_currency_and_rejects_mixed_currency(client):
    test_client, test_session = client
    header = "customer_id,customer_name,revenue,infrastructure_cost,ai_api_cost,storage_cost,processing_cost,usage_units,currency\n"
    gbp = (header + "uk,Acme,100,10,20,5,5,10,GBP\n").encode()
    result = test_client.post(
        "/api/v1/analyze/customers", headers=headers("gbp-analysis"),
        files={"file": ("customers.csv", gbp, "text/csv")},
    )
    assert result.status_code == 200
    assert result.json()["currency"] == "GBP"
    assert result.json()["summary"]["currency"] == "GBP"
    mixed = (header + "us,Acme,100,10,20,5,5,10,USD\neu,Acme,100,10,20,5,5,10,EUR\n").encode()
    rejected = test_client.post(
        "/api/v1/analyze/customers", headers=headers("mixed-analysis"),
        files={"file": ("customers.csv", mixed, "text/csv")},
    )
    assert rejected.status_code == 422
    with test_session() as db:
        assert db.scalar(select(func.count()).select_from(UsageEvent)) == 1


def test_rate_limit_buckets_increment_atomically_per_window(client):
    _, test_session = client
    with test_session() as db:
        assert increment_rate_limit_bucket(db, "client-hash", 100) == 1
        assert increment_rate_limit_bucket(db, "client-hash", 100) == 2
        assert increment_rate_limit_bucket(db, "client-hash", 101) == 1
        db.commit()


def test_dashboard_login_uses_signed_http_only_session(client):
    test_client, _ = client
    login = test_client.post("/api/v1/auth/login", json={"email": "owner@test.example", "password": "test-password"})
    assert login.status_code == 200
    cookie = login.cookies.get("marginpulse_session")
    assert cookie
    assert login.headers["set-cookie"].lower().find("httponly") >= 0
    assert test_client.get("/api/v1/auth/me").json()["customer_id"] == "tenant-a"
    assert test_client.get("/api/v1/usage").status_code == 200
    assert test_client.get("/api/v1/usage", headers={"X-API-Key": "invalid-key"}).status_code == 200
    assert test_client.post("/api/v1/auth/logout").json()["logged_out"] is True
    assert test_client.get("/api/v1/auth/me").status_code == 401


def test_dashboard_login_rejects_bad_credentials(client):
    test_client, _ = client
    response = test_client.post("/api/v1/auth/login", json={"email": "owner@test.example", "password": "wrong-password"})
    assert response.status_code == 401


def test_dashboard_can_create_list_and_revoke_api_keys(client):
    test_client, test_session = client
    test_client.post("/api/v1/auth/login", json={"email": "owner@test.example", "password": "test-password"})
    created = test_client.post("/api/v1/auth/api-keys", json={"name": "CI integration"})
    assert created.status_code == 200
    secret = created.json()["api_key"]
    key_id = created.json()["id"]
    assert secret.startswith("mp_live_")
    assert any(item["id"] == key_id and item["is_active"] for item in test_client.get("/api/v1/auth/api-keys").json()["items"])
    assert test_client.get("/api/v1/usage", headers={"X-API-Key": secret}).status_code == 200
    assert test_client.delete(f"/api/v1/auth/api-keys/{key_id}").json()["revoked"] is True
    with TestClient(app) as anonymous_client:
        anonymous_client.cookies.clear()
        denied = anonymous_client.get("/api/v1/usage", headers={"X-API-Key": secret})
        assert denied.status_code == 401, denied.text
    with test_session() as db:
        key = db.get(APIKey, key_id)
        assert key.revoked_at is not None
        assert key.key_hash == hash_api_key(secret)
        assert key.key_hash != secret


def test_dashboard_session_revocation_invalidates_existing_cookie(client):
    test_client, _ = client
    login = test_client.post("/api/v1/auth/login", json={"email": "owner@test.example", "password": "test-password"})
    assert login.status_code == 200
    assert test_client.get("/api/v1/auth/me").status_code == 200
    assert test_client.post("/api/v1/auth/sessions/revoke").status_code == 200
    assert test_client.get("/api/v1/auth/me").status_code == 401


def test_analysis_is_tenant_scoped(client):
    test_client, test_session = client
    result = test_client.post("/api/v1/analyze/customers", headers=headers(), files={"file": ("customers.csv", CSV, "text/csv")}).json()
    with test_session() as db:
        db.add(APIKey(customer_id="tenant-b", key_hash=hash_api_key("other-key")))
        db.commit()
    response = test_client.get(f"/api/v1/analyses/{result['analysis_id']}", headers={"X-API-Key": "other-key"})
    assert response.status_code == 404


def test_idempotency_key_cannot_be_reused_for_another_operation(client):
    test_client, _ = client
    test_client.post("/api/v1/analyze/customers", headers=headers("shared-key"), files={"file": ("customers.csv", CSV, "text/csv")})
    response = test_client.post(
        "/api/v1/analyze/pricing-simulation",
        headers=headers("shared-key"),
        json={"customers": [{"customer_id": "c1", "revenue": 100}], "price_increase_pct": 5},
    )
    assert response.status_code == 409


def test_pricing_simulation_retry_records_only_one_usage_event(client):
    test_client, test_session = client
    body = {"customers": [{
        "customer_id": "c1", "customer_name": "Acme", "revenue": 100,
        "infrastructure_cost": 10, "ai_api_cost": 20, "storage_cost": 5,
        "processing_cost": 5, "usage_units": 10,
    }], "price_increase_pct": 20}
    first = test_client.post("/api/v1/analyze/pricing-simulation", headers=headers("price-1"), json=body)
    retry = test_client.post("/api/v1/analyze/pricing-simulation", headers=headers("price-1"), json=body)
    assert first.status_code == retry.status_code == 200
    assert first.json()["operation_id"] == retry.json()["operation_id"]
    assert retry.json()["duplicate"] is True
    with test_session() as db:
        assert db.scalar(select(func.count()).select_from(UsageEvent)) == 1
        assert db.scalar(select(UsageEvent.operation_type)) == "pricing_simulation"


def test_same_idempotency_key_rejects_changed_payload(client):
    test_client, test_session = client
    headers_with_key = headers("changed-input")
    first = test_client.post("/api/v1/analyze/pricing-simulation", headers=headers_with_key, json={
        "customers": [{"customer_id": "c1", "revenue": 100, "usage_units": 1}],
        "price_increase_pct": 5,
    })
    changed = test_client.post("/api/v1/analyze/pricing-simulation", headers=headers_with_key, json={
        "customers": [{"customer_id": "c1", "revenue": 100, "usage_units": 1}],
        "price_increase_pct": 10,
    })
    assert first.status_code == 200
    assert changed.status_code == 409
    with test_session() as db:
        assert db.scalar(select(func.count()).select_from(UsageEvent)) == 1


def test_legacy_idempotency_event_preserves_duplicate_behavior(client):
    test_client, test_session = client
    key = "legacy-retry"
    original = {"customers": [{"customer_id": "c1", "revenue": 100}], "price_increase_pct": 5}
    first = test_client.post("/api/v1/analyze/pricing-simulation", headers=headers(key), json=original)
    with test_session() as db:
        db.scalar(select(UsageEvent)).request_hash = "legacy"
        db.commit()
    retry = test_client.post("/api/v1/analyze/pricing-simulation", headers=headers(key), json={
        "customers": [{"customer_id": "c1", "revenue": 100}], "price_increase_pct": 10,
    })
    assert first.status_code == retry.status_code == 200
    assert retry.json()["duplicate"] is True
    assert retry.json()["result"] == first.json()["result"]


def test_stripe_webhook_is_idempotent(client, monkeypatch):
    test_client, test_session = client
    import stripe

    monkeypatch.setattr("app.main.settings.stripe_webhook_secret", "whsec_test")
    monkeypatch.setattr(
        stripe.Webhook, "construct_event",
        lambda payload, signature, secret: {
            "id": "evt_test_once",
            "type": "invoice.paid",
            "data": {"object": {"customer": "cus_test", "status": "paid", "metadata": {}}},
        },
    )
    call = lambda: test_client.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "test"}, content=json.dumps({"event": "ignored"}))
    assert call().json()["duplicate"] is False
    assert call().json()["duplicate"] is True
    with test_session() as db:
        assert db.scalar(select(func.count()).select_from(BillingEvent)) == 1


def test_billing_usage_total_includes_all_events_beyond_history_limit(client):
    test_client, test_session = client
    with test_session() as db:
        db.add_all([
            UsageEvent(
                customer_id="tenant-a", operation_id=f"op-{index}", operation_type="pricing_simulation",
                quantity=1, unit_price=0.25, idempotency_key=f"billing-{index}",
                billing_status="pending", result_json="{}",
            )
            for index in range(105)
        ])
        db.commit()
    billing = test_client.get("/api/v1/billing", headers={"X-API-Key": API_KEY}).json()
    usage_history = test_client.get("/api/v1/usage", headers={"X-API-Key": API_KEY}).json()
    assert billing["usage_total"] == 26.25
    assert len(usage_history["items"]) == 100


def test_checkout_reuses_customer_and_uses_configured_origin(client, monkeypatch):
    test_client, test_session = client
    import stripe

    customer_calls = []
    checkout_calls = []
    monkeypatch.setattr("app.main.SessionLocal", test_session)
    monkeypatch.setattr("app.main.settings.stripe_secret_key", "sk_test_placeholder")
    monkeypatch.setattr("app.main.settings.stripe_webhook_secret", "whsec_test_placeholder")
    monkeypatch.setattr("app.main.settings.stripe_price_id", "price_test")
    monkeypatch.setattr("app.main.settings.dashboard_origin", "https://dashboard.example")
    monkeypatch.setattr(
        stripe.Customer, "create",
        lambda **kwargs: customer_calls.append(kwargs) or SimpleNamespace(id="cus_test"),
    )
    monkeypatch.setattr(
        stripe.checkout.Session, "create",
        lambda **kwargs: checkout_calls.append(kwargs) or SimpleNamespace(url="https://checkout.example/session"),
    )

    first = test_client.post("/api/v1/billing/checkout", headers={"X-API-Key": API_KEY})
    second = test_client.post("/api/v1/billing/checkout", headers={"X-API-Key": API_KEY})

    assert first.json()["checkout_url"] == second.json()["checkout_url"]
    assert len(customer_calls) == 1
    assert customer_calls[0]["idempotency_key"].startswith("marginpulse-customer-")
    assert checkout_calls[0]["success_url"] == "https://dashboard.example/dashboard?checkout=success"
    assert checkout_calls[0]["cancel_url"] == "https://dashboard.example/dashboard?checkout=cancelled"
    with test_session() as db:
        assert db.get(StripeCustomer, "tenant-a").stripe_customer_id == "cus_test"


def test_invoice_and_subscription_webhooks_update_billing_state(client, monkeypatch):
    test_client, test_session = client
    import stripe

    monkeypatch.setattr("app.main.settings.stripe_webhook_secret", "whsec_test")
    events = iter([
        {
            "id": "evt_sub_active", "type": "customer.subscription.updated",
            "data": {"object": {"id": "sub_test", "customer": "cus_test", "status": "active", "current_period_end": 2_000_000_000, "metadata": {"customer_id": "tenant-a"}}},
        },
        {
            "id": "evt_invoice_paid", "type": "invoice.paid",
            "data": {"object": {"customer": "cus_test", "status": "paid", "number": "INV-001", "currency": "eur", "amount_paid": 1250, "amount_due": 1250, "hosted_invoice_url": "https://invoice.example/1", "metadata": {"customer_id": "tenant-a"}}},
        },
    ])
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda *args: next(events))
    for _ in range(2):
        response = test_client.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "test"}, content=b"{}")
        assert response.json()["duplicate"] is False
    billing = test_client.get("/api/v1/billing", headers={"X-API-Key": API_KEY}).json()
    assert billing["subscription"]["status"] == "active"
    assert billing["subscription"]["payment_status"] == "paid"
    assert billing["subscription"]["current_period_end"] is not None
    assert billing["invoices"][0]["invoice_number"] == "INV-001"
    assert billing["invoices"][0]["currency"] == "EUR"
    assert billing["invoices"][0]["amount_paid"] == 12.5
    with test_session() as db:
        assert db.get(TenantBilling, "tenant-a").stripe_subscription_id == "sub_test"


def test_meter_outbox_retries_and_marks_submission_once(client, monkeypatch):
    _, test_session = client
    import stripe

    calls = []

    def unavailable(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("temporary Stripe outage")

    monkeypatch.setattr("app.billing.settings.stripe_secret_key", "sk_test_placeholder")
    monkeypatch.setattr(stripe.billing.MeterEvent, "create", unavailable)
    with test_session() as db:
        db.add(StripeCustomer(customer_id="tenant-a", stripe_customer_id="cus_meter_test"))
        usage = UsageEvent(
            customer_id="tenant-a", operation_id="op-meter-test", operation_type="pricing_simulation",
            quantity=1, unit_price=0.25, idempotency_key="meter-test", result_json="{}",
        )
        db.add(usage)
        db.flush()
        db.add(MeterOutbox(usage_event_id=usage.id))
        db.commit()

    with test_session() as db:
        assert flush_meter_outbox(db) == 0
    with test_session() as db:
        outbox = db.scalar(select(MeterOutbox))
        assert outbox.status == "pending"
        assert outbox.attempts == 1
        assert "temporary Stripe outage" in outbox.last_error

    monkeypatch.setattr(
        stripe.billing.MeterEvent, "create",
        lambda **kwargs: calls.append(kwargs) or SimpleNamespace(id="meter-event-test"),
    )
    with test_session() as db:
        assert flush_meter_outbox(db) == 1
    with test_session() as db:
        outbox = db.scalar(select(MeterOutbox))
        usage = db.scalar(select(UsageEvent))
        assert outbox.status == "sent"
        assert outbox.attempts == 2
        assert usage.billing_status == "submitted"
        assert calls[0]["identifier"] == calls[1]["identifier"] == f"usage-{usage.id}"
