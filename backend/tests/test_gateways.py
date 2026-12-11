"""Per-tenant Stripe gateway resolution (self-serve spec §3; Review Focus 1 and 5).

These tests drop the conftest overrides of the gateway dependencies so the real resolution runs, and replace
`app.stripe_gateway.build_gateway` so every key that gets built maps to its own recording fake.
"""

import importlib.util
import logging
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.routing import APIRoute
from sqlalchemy.orm import sessionmaker

from app import stripe_gateway
from app.config import settings
from app.deps import Principal
from app.gateways import gateway_for_tenant, get_gateway, get_optional_gateway, get_platform_gateway
from app.main import app
from app.models import PricingPlan, Tenant
from app.money import Tier, tiers_to_json
from tests.conftest import connect_key
from tests.factories import ts
from tests.fakes import FakeStripeGateway, kwargs_of

PLATFORM_KEY = "sk_test_platform"
CONNECT_FIRST = "Connect Stripe first"
RECONNECT = "Reconnect Stripe: the stored key can no longer be read."

# Every route that depends on get_gateway. Later tasks append theirs; test_stripe_routes_list_is_complete enforces it.
STRIPE_ROUTES = [
    ("POST", "/api/v1/setup/checkout-link"),
    ("POST", "/api/v1/setup/sync-stripe"),
    ("POST", "/api/v1/deals"),
    ("POST", "/api/v1/deals/{deal_id}/approve"),
    ("POST", "/api/v1/deals/{deal_id}/retry"),
    ("POST", "/api/v1/invoices/{invoice_id}/recheck"),
    ("POST", "/api/v1/invoices/{invoice_id}/correct"),
    ("POST", "/api/v1/invoices/{invoice_id}/release"),
    ("GET", "/api/v1/demo/stripe-sync"),
    ("POST", "/api/v1/demo/inject-duplicate"),
    ("POST", "/api/v1/demo/advance-clock"),
    ("POST", "/api/v1/plans"),
    ("PUT", "/api/v1/plans/{plan_key}"),
    ("POST", "/api/v1/customers"),
    ("POST", "/api/v1/customers/{customer_id}/portal"),
    ("PUT", "/api/v1/customers/{customer_id}/alert"),
    ("GET", "/api/v1/usage/reconcile"),
    ("POST", "/api/v1/usage/cancel-at-source"),
    ("POST", "/api/v1/deals/{deal_id}/quote"),
    ("GET", "/api/v1/deals/{deal_id}/quote/pdf"),
]

PLAN_BODY = {"name": "Growth", "platform_fee_cents": 1000, "unit": "tokens",
             "tiers": [{"up_to_display": None, "unit_amount_micros": 2000}]}


def _body(path: str, selfserve) -> dict | None:
    return {
        "/api/v1/setup/checkout-link": {"name": "Acme Client Two", "country": "US", "external_ref": "acme_c2"},
        "/api/v1/deals": {"end_customer_id": selfserve.customer.id, "kind": "discount", "percent_off": 10,
                          "duration": "once"},
        "/api/v1/usage/cancel-at-source": {"end_customer_id": selfserve.customer.id, "identifiers": ["x"]},
        "/api/v1/deals/{deal_id}/approve": {"reason": "Strategic account"},
        "/api/v1/invoices/{invoice_id}/release": {"reason": "Checked by hand"},
        "/api/v1/demo/inject-duplicate": {"end_customer_id": selfserve.customer.id, "minutes": 20},
        "/api/v1/customers/{customer_id}/alert": {"threshold_units": 100},
        "/api/v1/plans": PLAN_BODY,
        "/api/v1/plans/{plan_key}": PLAN_BODY,
        "/api/v1/customers": {"name": "Acme Client Two", "email": "ap@client2.example", "country": "US",
                              "external_ref": "acme_c2", "plan_key": "growth"},
    }.get(path)


@pytest.fixture()
def fakes(monkeypatch):
    """key -> the fake gateway built for it; the platform key is configured but only built when resolved."""
    built: dict[str, FakeStripeGateway] = {}
    monkeypatch.setattr(stripe_gateway, "build_gateway", lambda key: built.setdefault(key, FakeStripeGateway()))
    monkeypatch.setattr(settings, "stripe_secret_key", PLATFORM_KEY)
    return built


@pytest.fixture()
def real_api(api):
    """The `api` client with the real gateway dependencies (conftest overrides them with one fake)."""
    for dependency in (get_gateway, get_optional_gateway, get_platform_gateway):
        app.dependency_overrides.pop(dependency, None)
    return api


def _acme_plan(db, tenant_id: str) -> None:
    db.add(PricingPlan(tenant_id=tenant_id, plan_key="growth", name="Growth", platform_fee_cents=0,
                       tiers_json=tiers_to_json([Tier(None, 20_000)]), stripe_metered_price_id="price_acme_growth",
                       stripe_platform_price_id="price_acme_platform"))
    db.commit()


# --- gateway_for_tenant ------------------------------------------------------------------------------------

def test_tenant_with_key_gets_own_gateway(db, selfserve, fakes):
    db.add(Tenant(id="beta-tools-q9z1", name="Beta Tools", source="self_serve", usage_unit="requests"))
    db.commit()
    connect_key(db, selfserve.tenant_id, "sk_test_A")
    connect_key(db, "beta-tools-q9z1", "sk_test_B")
    assert gateway_for_tenant(db, selfserve.tenant_id) is fakes["sk_test_A"]
    assert gateway_for_tenant(db, "beta-tools-q9z1") is fakes["sk_test_B"]
    assert set(fakes) == {"sk_test_A", "sk_test_B"}  # the platform key was never built
    principal = Principal(selfserve.tenant_id, "api", "api:Test key", "integration")
    assert get_gateway(principal=principal, db=db) is fakes["sk_test_A"]


def test_seeded_tenant_without_key_uses_platform_key(db, tenant, fakes):
    assert gateway_for_tenant(db, tenant.tenant_id) is fakes[PLATFORM_KEY]
    assert gateway_for_tenant(db, "legacy-without-row") is fakes[PLATFORM_KEY]
    assert set(fakes) == {PLATFORM_KEY}


def test_selfserve_without_key_gets_none(db, selfserve, fakes):
    assert gateway_for_tenant(db, selfserve.tenant_id) is None
    assert fakes == {}  # build_gateway never called: no fallback to the platform key


# --- request dependencies ----------------------------------------------------------------------------------

def test_request_uses_principals_tenant_key(real_api, db, tenant, selfserve, fakes):
    _acme_plan(db, selfserve.tenant_id)
    connect_key(db, selfserve.tenant_id, "sk_test_acme")

    real_api.login("finance@acme.example")
    assert real_api.post("/api/v1/setup/sync-stripe").status_code == 200
    assert kwargs_of(fakes["sk_test_acme"], "list_managed_subscriptions") == {"price_ids": ["price_acme_growth"]}
    assert fakes["sk_test_acme"].calls and PLATFORM_KEY not in fakes

    real_api.login("finance@aurva.example")
    assert real_api.post("/api/v1/setup/sync-stripe").status_code == 200
    assert sorted(kwargs_of(fakes[PLATFORM_KEY], "list_managed_subscriptions")["price_ids"]) == ["price_prem", "price_std"]
    assert len(fakes["sk_test_acme"].calls) == 1  # Aurva's request never touched Acme's key


def test_plan_builder_uses_the_tenants_own_key(real_api, db, tenant, selfserve, fakes):
    connect_key(db, selfserve.tenant_id, "sk_test_acme")
    real_api.login("finance@acme.example")
    assert real_api.post("/api/v1/plans", json=PLAN_BODY).status_code == 201
    assert kwargs_of(fakes["sk_test_acme"], "ensure_product") == {"product_id": "mp_acme_legal_x7k2_growth", "name": "Growth"}
    assert set(fakes) == {"sk_test_acme"}  # the platform key was never built


@pytest.mark.parametrize("method,path", STRIPE_ROUTES)
def test_stripe_routes_409_for_selfserve_without_key(real_api, selfserve, fakes, monkeypatch, method, path):
    monkeypatch.setattr(settings, "demo_console", True)
    real_api.login("finance@acme.example")
    r = real_api.request(method, path.format(deal_id="deal_acme", invoice_id="in_acme", plan_key="growth", customer_id="cust_acme"), json=_body(path, selfserve))
    assert r.status_code == 409 and r.json()["error"]["message"] == CONNECT_FIRST
    assert fakes == {}  # the platform key is configured but never used for a self-serve tenant


def _depends_on(dependant, target) -> bool:
    return any(d.call is target or _depends_on(d, target) for d in dependant.dependencies)


def test_stripe_routes_list_is_complete():
    found = {(method, route.path) for route in app.routes if isinstance(route, APIRoute)
             and _depends_on(route.dependant, get_gateway) for method in route.methods}
    assert found == set(STRIPE_ROUTES)


def test_setup_status_for_selfserve_without_key_uses_no_gateway(real_api, selfserve, fakes):
    real_api.login("finance@acme.example")
    r = real_api.get("/api/v1/setup/status")
    assert r.status_code == 200 and r.json()["checks"][0]["ok"] is False
    assert fakes == {}


def test_seeded_tenant_without_platform_key_gets_503(real_api, tenant, fakes, monkeypatch):
    monkeypatch.setattr(settings, "stripe_secret_key", None)
    real_api.login("finance@aurva.example")
    r = real_api.post("/api/v1/setup/sync-stripe")
    assert r.status_code == 503 and r.json()["error"]["message"] == "Stripe is not configured"


def test_unreadable_key_asks_to_reconnect_without_echo(real_api, db, selfserve, fakes, monkeypatch, caplog):
    connect_key(db, selfserve.tenant_id, "sk_test_acme_secret")
    monkeypatch.setattr(settings, "marginpulse_secret_key", Fernet.generate_key().decode())  # rotated
    real_api.login("finance@acme.example")
    with caplog.at_level(logging.WARNING, logger="app.gateways"):
        r = real_api.post("/api/v1/setup/sync-stripe")
    assert r.status_code == 409 and r.json()["error"]["message"] == RECONNECT
    assert "sk_" not in r.text
    assert fakes == {}  # no fallback to the platform key
    assert selfserve.tenant_id in caplog.text and "SecretUnreadable" in caplog.text
    assert "sk_" not in caplog.text
    assert gateway_for_tenant(db, selfserve.tenant_id) is None


def test_missing_server_secret_never_falls_back_to_platform(real_api, db, selfserve, fakes, monkeypatch):
    connect_key(db, selfserve.tenant_id, "sk_test_acme_secret")
    monkeypatch.setattr(settings, "marginpulse_secret_key", None)
    real_api.login("finance@acme.example")
    r = real_api.post("/api/v1/setup/sync-stripe")
    assert r.status_code == 503 and r.json()["error"]["message"] == "Stripe is not configured"
    assert "sk_" not in r.text and fakes == {}
    assert gateway_for_tenant(db, selfserve.tenant_id) is None


def test_webhook_uses_platform_gateway(real_api, db, tenant, selfserve, fakes, monkeypatch):
    import stripe
    connect_key(db, selfserve.tenant_id, "sk_test_acme")
    platform = fakes.setdefault(PLATFORM_KEY, FakeStripeGateway())
    platform.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], ts("2027-01-10"), ts("2027-02-10"))
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_test")
    event = {"id": "evt_platform", "type": "customer.subscription.updated",
             "data": {"object": {"id": "sub_bluefin", "customer": "cus_bluefin", "status": "active"}}}
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda *a: event)
    r = real_api.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}")
    assert r.status_code == 200
    assert kwargs_of(platform, "get_subscription") == {"subscription_id": "sub_bluefin"}
    assert set(fakes) == {PLATFORM_KEY}


# --- MCP server --------------------------------------------------------------------------------------------

MCP_SERVER_PATH = Path(__file__).resolve().parents[2] / "mcp-server" / "server.py"


def test_mcp_resolves_the_tenants_gateway(db_engine, db, selfserve, fakes, monkeypatch):
    spec = importlib.util.spec_from_file_location("marginpulse_test_mcp_gateways", MCP_SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "SessionLocal", sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False))
    assert module.propose_discount("acme_c1", 10, api_key=selfserve.api_key) == {
        "status": "error", "error": CONNECT_FIRST}
    assert fakes == {}
    connect_key(db, selfserve.tenant_id, "sk_test_acme")
    assert module._gateway(selfserve.tenant_id) is fakes["sk_test_acme"]
