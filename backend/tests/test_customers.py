"""Customers per tenant (self-serve spec §6): Checkout per plan, net-30 Add customer, tenant-scoped import."""

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import AuditEvent, EndCustomer, PricingPlan
from app.money import Tier, tiers_to_json
from app.webhooks import handle_event
from tests.conftest import connect_key
from tests.test_gateways import fakes, real_api  # noqa: F401
from tests.fakes import kwargs_of

TID = "acme-legal-x7k2"
BODY = {"name": "Acme Client Two", "email": "ap@client2.example", "country": "us", "external_ref": "client_2",
        "plan_key": "net30"}


@pytest.fixture()
def acme(api, selfserve, db):
    connect_key(db, selfserve.tenant_id, "sk_test_acme")
    db.add_all([
        PricingPlan(tenant_id=TID, plan_key="growth", name="Growth", platform_fee_cents=1000,
                    tiers_json=tiers_to_json([Tier(None, 2_000)]), stripe_platform_price_id="price_growth_fee",
                    stripe_metered_price_id="price_growth_usage"),
        PricingPlan(tenant_id=TID, plan_key="net30", name="Net 30", platform_fee_cents=0,
                    tiers_json=tiers_to_json([Tier(None, 2_000)]), stripe_metered_price_id="price_net30_usage",
                    collection_method="send_invoice", days_until_due=30),
    ])
    db.commit()
    assert api.login("finance@acme.example").status_code == 200
    return selfserve


def _message(r):
    return r.json()["error"]["message"]


def test_add_customer_creates_send_invoice_subscription(api, acme, fake_stripe, db):
    r = api.post("/api/v1/customers", json=BODY)
    assert r.status_code == 201 and r.json()["collection"] == {"method": "send_invoice", "days_until_due": 30}
    assert r.json()["plan_key"] == "net30" and r.json()["external_ref"] == "client_2"
    sub = kwargs_of(fake_stripe, "create_subscription")
    assert sub["collection"] == {"method": "send_invoice", "days_until_due": 30}
    assert sub["price_ids"] == [] and sub["metered_price_ids"] == ["price_net30_usage"]
    cust = kwargs_of(fake_stripe, "create_customer")
    assert cust["address"] == {"country": "US"} and cust["payment_method"] is None and cust["test_clock"] is None
    ec = db.scalar(select(EndCustomer).where(EndCustomer.tenant_id == TID, EndCustomer.external_ref == "client_2"))
    assert ec.stripe_subscription_id == r.json()["stripe_subscription_id"]
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "customer.added"))
    assert audit.tenant_id == TID


def test_add_customer_sends_address_with_country(api, acme, fake_stripe):
    r = api.post("/api/v1/customers", json={**BODY, "address": {"line1": "1 Main St", "city": "Austin",
                                                                 "state": "TX", "postal_code": "78701"}})
    assert r.status_code == 201
    assert kwargs_of(fake_stripe, "create_customer")["address"] == {
        "line1": "1 Main St", "city": "Austin", "state": "TX", "postal_code": "78701", "country": "US"}


def test_add_customer_rejects_card_plan(api, acme, fake_stripe):
    r = api.post("/api/v1/customers", json={**BODY, "plan_key": "growth"})
    assert r.status_code == 409 and _message(r) == "This plan charges a card. Send a Checkout link instead."
    assert not any(m == "create_customer" for m, _ in fake_stripe.calls)


def test_add_customer_rejects_duplicate_ref(api, acme):
    assert api.post("/api/v1/customers", json={**BODY, "external_ref": "acme_c1"}).status_code == 409
    r = api.post("/api/v1/customers", json={**BODY, "external_ref": "acme_c1"})
    assert _message(r) == "A customer with this external reference already exists"


def test_add_customer_test_clock_only_with_demo_console(api, acme, monkeypatch, fake_stripe, db):
    monkeypatch.setattr(settings, "demo_console", False)
    r = api.post("/api/v1/customers", json={**BODY, "test_clock": True})
    assert r.status_code == 403 and _message(r) == "Test clocks are only available with the demo console"
    assert not any(m == "create_test_clock" for m, _ in fake_stripe.calls)
    monkeypatch.setattr(settings, "demo_console", True)
    r = api.post("/api/v1/customers", json={**BODY, "test_clock": True})
    assert r.status_code == 201
    clock = kwargs_of(fake_stripe, "create_test_clock")
    assert clock["name"] == f"marginpulse-{TID}-client_2" and clock["frozen_time"] == 1_797_724_800
    assert kwargs_of(fake_stripe, "create_customer")["test_clock"]
    ec = db.scalar(select(EndCustomer).where(EndCustomer.external_ref == "client_2"))
    assert ec.stripe_clock_id


def test_checkout_link_uses_chosen_plan_and_tenant(api, acme, fake_stripe):
    r = api.post("/api/v1/setup/checkout-link", json={"name": "Acme Client Two", "country": "us",
                                                      "external_ref": "acme_c2", "plan_key": "growth"})
    assert r.status_code == 200
    kw = kwargs_of(fake_stripe, "create_checkout_session")
    assert kw["price_ids"] == ["price_growth_fee", "price_growth_usage"] and kw["metered_price_ids"] == ["price_growth_usage"]
    assert kw["metadata"] == {"tenant_id": TID, "external_ref": "acme_c2", "name": "Acme Client Two",
                              "country": "US", "plan_key": "growth"}


def test_checkout_link_without_fee_price_omits_it(api, acme, fake_stripe, db):
    plan = db.get(PricingPlan, (TID, "growth"))
    plan.platform_fee_cents, plan.stripe_platform_price_id = 0, None  # a usage-only plan has no fee price
    db.commit()
    r = api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "US", "external_ref": "x1",
                                                      "plan_key": "growth"})
    assert r.status_code == 200
    assert kwargs_of(fake_stripe, "create_checkout_session")["price_ids"] == ["price_growth_usage"]


FEE_MISSING = "This plan's fee price is missing in Stripe. Save the plan again."


def test_checkout_link_refuses_a_fee_plan_without_its_fee_price(api, acme, fake_stripe, db):
    db.get(PricingPlan, (TID, "growth")).stripe_platform_price_id = None  # fee 1000¢ but no Stripe price for it
    db.commit()
    r = api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "US", "external_ref": "x1",
                                                      "plan_key": "growth"})
    assert r.status_code == 409 and _message(r) == FEE_MISSING
    assert not any(m == "create_checkout_session" for m, _ in fake_stripe.calls)


def test_add_customer_refuses_a_fee_plan_without_its_fee_price(api, acme, fake_stripe, db):
    db.get(PricingPlan, (TID, "net30")).platform_fee_cents = 500
    db.commit()
    r = api.post("/api/v1/customers", json=BODY)
    assert r.status_code == 409 and _message(r) == FEE_MISSING
    assert not any(m == "create_customer" for m, _ in fake_stripe.calls)


def test_add_customer_stripe_failure_names_email_and_country(api, acme, fake_stripe, db):
    fake_stripe.fail_next["create_customer"] = RuntimeError("Invalid country: sk_test_secret leaked")
    r = api.post("/api/v1/customers", json={**BODY, "country": "IN"})
    assert r.status_code == 502
    assert _message(r) == "Stripe could not create the customer. Check the email and billing country."
    assert "sk_test" not in r.text
    assert db.scalar(select(EndCustomer).where(EndCustomer.external_ref == "client_2")) is None


def test_checkout_link_rejects_send_invoice_plan(api, acme):
    r = api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "US", "external_ref": "x1",
                                                      "plan_key": "net30"})
    assert r.status_code == 409 and _message(r) == "This plan bills by invoice. Use Add customer."


def test_selfserve_plan_named_standard_without_a_fee_gets_a_checkout_link(api, acme, fake_stripe, db):
    # The "Standard needs its fee price" rule is the seeded demo's bootstrap check, not a self-serve rule.
    db.add(PricingPlan(tenant_id=TID, plan_key="standard", name="Standard", platform_fee_cents=0,
                       tiers_json=tiers_to_json([Tier(None, 2_000)]), stripe_metered_price_id="price_standard_usage"))
    db.commit()
    r = api.post("/api/v1/setup/checkout-link", json={"name": "X", "country": "US", "external_ref": "x1",
                                                      "plan_key": "standard"})
    assert r.status_code == 200, r.text
    kw = kwargs_of(fake_stripe, "create_checkout_session")
    assert kw["price_ids"] == ["price_standard_usage"] and kw["metered_price_ids"] == ["price_standard_usage"]


def test_aurva_standard_without_its_fee_price_still_asks_for_bootstrap(api, tenant, fake_stripe, db):
    db.get(PricingPlan, ("aurva", "standard")).stripe_platform_price_id = None
    db.commit()
    api.login("finance@aurva.example")
    r = api.post("/api/v1/setup/checkout-link", json={"name": "Zed", "country": "us", "external_ref": "zed"})
    assert r.status_code == 409 and _message(r) == "Standard plan is not synced — run make stripe-bootstrap"
    assert not any(m == "create_checkout_session" for m, _ in fake_stripe.calls)


def test_aurva_checkout_link_defaults_to_standard(api, tenant, fake_stripe):
    api.login("finance@aurva.example")
    r = api.post("/api/v1/setup/checkout-link", json={"name": "Zed", "country": "us", "external_ref": "zed"})
    assert r.status_code == 200
    kw = kwargs_of(fake_stripe, "create_checkout_session")
    assert kw["price_ids"] == ["price_platform", "price_std"] and kw["metered_price_ids"] == ["price_std"]
    assert kw["success_url"].endswith("/dashboard?checkout=success")
    assert kw["cancel_url"].endswith("/dashboard/setup?checkout=cancelled")
    assert kw["metadata"]["tenant_id"] == "aurva"


def test_import_is_tenant_scoped(api, tenant, acme, fake_stripe, db):
    fake_stripe.add_subscription("sub_aurva_new", "cus_aurva_new", ["price_platform", "price_std"], 1, 2)
    fake_stripe.add_subscription("sub_acme_new", "cus_acme_new", ["price_growth_fee", "price_growth_usage"], 1, 2)
    r = api.post("/api/v1/setup/sync-stripe")
    assert r.status_code == 200 and r.json() == {"imported": 1}
    rows = db.scalars(select(EndCustomer).where(EndCustomer.stripe_subscription_id.in_(["sub_aurva_new", "sub_acme_new"]))).all()
    assert [(c.tenant_id, c.plan_key) for c in rows] == [(TID, "growth")]


def test_import_includes_subscriptions_on_archived_prices(api, acme, fake_stripe, db):
    plan = db.get(PricingPlan, (TID, "growth"))
    plan.previous_prices = [{"version": 1, "metered_price_id": "price_old_usage", "platform_price_id": "price_old_fee"}]
    db.commit()
    fake_stripe.add_subscription("sub_old", "cus_old", ["price_old_fee", "price_old_usage"], 1, 2)
    r = api.post("/api/v1/setup/sync-stripe")
    assert r.json() == {"imported": 1}
    assert db.scalar(select(EndCustomer.plan_key).where(EndCustomer.stripe_subscription_id == "sub_old")) == "growth"


def test_onboard_matches_previous_prices_and_chosen_plan(db, acme, fake_stripe):
    plan = db.get(PricingPlan, (TID, "growth"))
    plan.previous_prices = [{"version": 1, "metered_price_id": "price_old_usage"}]
    db.commit()
    fake_stripe.add_subscription("sub_o", "cus_o", ["price_old_usage"], 1, 2)
    event = {"type": "checkout.session.completed", "data": {"object": {
        "customer": "cus_o", "subscription": "sub_o",
        "metadata": {"tenant_id": TID, "external_ref": "o1", "name": "O", "country": "US", "plan_key": "growth"}}}}
    assert handle_event(db, fake_stripe, event, now=1, tenant_id=TID) == "onboarded"
    assert db.scalar(select(EndCustomer.plan_key).where(EndCustomer.external_ref == "o1")) == "growth"


def test_customers_require_connected_stripe(real_api, selfserve, fakes):
    real_api.login("finance@acme.example")
    r = real_api.post("/api/v1/customers", json=BODY)
    assert r.status_code == 409 and _message(r) == "Connect Stripe first"


# --- Task 17 (B): Customer Portal ----------------------------------------------------------------------------

def test_portal_creates_configuration_once(api, acme, fake_stripe):
    cid = acme.customer.id
    r1 = api.post(f"/api/v1/customers/{cid}/portal")
    r2 = api.post(f"/api/v1/customers/{cid}/portal")
    assert r1.status_code == 200 and r1.json() == {"url": "https://billing.stripe.com/p/session/test_1"}
    assert r2.json() == {"url": "https://billing.stripe.com/p/session/test_2"}
    assert len(fake_stripe.portal_configs) == 1
    kw = kwargs_of(fake_stripe, "create_portal_session")
    assert kw == {"customer": "cus_acme1", "return_url": f"{settings.dashboard_origin}/dashboard/customers/{cid}"}


def test_portal_audited(api, acme, db):
    api.post(f"/api/v1/customers/{acme.customer.id}/portal")
    assert db.scalar(select(AuditEvent).where(AuditEvent.action == "customer.portal_link_created")) is not None


def test_portal_is_tenant_scoped(api, tenant, acme, fake_stripe):
    r = api.post(f"/api/v1/customers/{tenant.customers['bluefin'].id}/portal")
    assert r.status_code == 404
    assert not any(n == "create_portal_session" for n, _ in fake_stripe.calls)
