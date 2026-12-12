"""Plan builder (self-serve spec §4): meter, product and prices in the company's own Stripe; GET /plans per unit."""

import json
import logging
import re

import pytest
import stripe
from sqlalchemy import select

from app.models import AuditEvent, MarginPolicy, PricingPlan, Tenant
from app.plans import plan_key_for, price_fingerprint
from tests.conftest import SELFSERVE_API_KEY, connect_key

GROWTH = {"name": "Growth", "platform_fee_cents": 1000, "unit": "tokens",
          "tiers": [{"up_to_display": 1000000, "unit_amount_micros": 2000}, {"up_to_display": None, "unit_amount_micros": 1500}]}
TID = "acme-legal-x7k2"
SEEDED = "Seeded workspaces manage plans with make stripe-bootstrap."
TIERS_RULE = "Tiers must rise and end with an unlimited tier."


@pytest.fixture()
def acme(api, selfserve, db):
    """Acme connected with its own test key and signed in as a finance admin."""
    connect_key(db, selfserve.tenant_id, "sk_test_acme")
    assert api.login("finance@acme.example").status_code == 200
    return selfserve


def _plan(name, **over):
    return {**GROWTH, "name": name, **over}


def _message(r):
    return r.json()["error"]["message"]


def _prices(fake, kind):
    return [kw for m, kw in fake.calls if m == "ensure_price" and kw["spec"]["type"] == kind]


def kwargs_of_meter(fake):
    return next(kw for m, kw in reversed(fake.calls) if m == "ensure_meter")


def _checks(api):
    return {c["key"]: c for c in api.get("/api/v1/setup/status").json()["checks"]}


def test_create_token_plan_sends_decimal_tiers(api, acme, fake_stripe, db):
    r = api.post("/api/v1/plans", json=GROWTH)
    assert r.status_code == 201
    metered = next(kw for m, kw in fake_stripe.calls if m == "ensure_price" and kw["spec"]["type"] == "metered")
    assert metered["spec"]["tiers"] == [{"up_to": 1000000, "unit_amount_decimal": "0.0002"},
                                        {"up_to": None, "unit_amount_decimal": "0.00015"}]
    assert metered["lookup_key"] == "mp_acme_legal_x7k2_growth_usage_v1" and metered["spec"]["product"] == "mp_acme_legal_x7k2_growth"
    assert metered["spec"]["meter_event_name"] == "mp_usage_acme_legal_x7k2"
    assert ("ensure_meter", {"event_name": "mp_usage_acme_legal_x7k2", "display_name": "MarginPulse tokens"}) in fake_stripe.calls
    assert ("ensure_product", {"product_id": "mp_acme_legal_x7k2_growth", "name": "Growth"}) in fake_stripe.calls
    [fee] = _prices(fake_stripe, "licensed")
    assert fee["lookup_key"] == "mp_acme_legal_x7k2_growth_fee_v1"
    fee_spec = {"type": "licensed", "unit_amount": 1000, "interval": "month", "product": "mp_acme_legal_x7k2_growth"}
    assert fee["spec"] == {**fee_spec, "fingerprint": price_fingerprint(fee_spec)}
    assert re.fullmatch(r"[0-9a-f]{16}", fee["spec"]["fingerprint"])
    metered_spec = {k: v for k, v in metered["spec"].items() if k != "fingerprint"}
    assert metered["spec"]["fingerprint"] == price_fingerprint(metered_spec) != fee["spec"]["fingerprint"]

    db.expire_all()
    assert db.get(Tenant, acme.tenant_id).usage_unit == "tokens"
    plan = db.get(PricingPlan, (TID, "growth"))
    assert plan.tiers_json == [{"up_to": 1000000, "unit_amount_micros": 2000}, {"up_to": None, "unit_amount_micros": 1500}]
    assert (plan.version, plan.platform_fee_cents, plan.stripe_product_id) == (1, 1000, "mp_acme_legal_x7k2_growth")
    assert plan.stripe_metered_price_id == fake_stripe.prices["mp_acme_legal_x7k2_growth_usage_v1"]
    assert plan.stripe_platform_price_id == fake_stripe.prices["mp_acme_legal_x7k2_growth_fee_v1"]
    assert db.get(MarginPolicy, TID).stripe_meter_id == fake_stripe.meters["mp_usage_acme_legal_x7k2"]
    audit = db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == TID, AuditEvent.action == "plan.created")).one()
    assert json.loads(audit.details_json) == {"plan_key": "growth", "version": 1, "metered_price_id": plan.stripe_metered_price_id}
    assert audit.actor == "finance@acme.example"

    body = r.json()
    assert body["plan_key"] == "growth" and body["version"] == 1 and body["name"] == "Growth"
    assert body["stripe"] == {"product_id": "mp_acme_legal_x7k2_growth", "platform_price_id": plan.stripe_platform_price_id,
                              "metered_price_id": plan.stripe_metered_price_id}


def test_get_plans_reports_unit_and_micros(api, acme):
    created = api.post("/api/v1/plans", json=GROWTH).json()
    for headers in ({}, {"X-API-Key": SELFSERVE_API_KEY}):  # session or API key
        body = api.get("/api/v1/plans", headers=headers).json()
        assert (body["unit"], body["unit_label"], body["per"], body["price_suffix"]) == ("tokens", None, 1000, "/1K tokens")
        [plan] = body["plans"]
        assert plan == {
            "plan_key": "growth", "name": "Growth", "version": 1, "platform_fee_cents": 1000,
            "tiers": [{"up_to": 1000000, "unit_amount_micros": 2000}, {"up_to": None, "unit_amount_micros": 1500}],
            "collection": {"method": "charge_automatically", "days_until_due": None},
            "billing_basis": "flat", "target_margin_pct": None,
            "stripe": created["stripe"],
        }


def test_aurva_plans_payload(api, tenant):
    api.login("sales@aurva.example")
    body = api.get("/api/v1/plans").json()
    assert (body["unit"], body["unit_label"], body["per"], body["price_suffix"]) == ("minutes", None, 1, "/min")
    std, prem = body["plans"]
    assert [p["plan_key"] for p in body["plans"]] == ["standard", "premium"]
    assert [{"up_to": t["up_to"], "unit_amount_micros": t["unit_amount_micros"]} for t in std["tiers"]] == [
        {"up_to": 10000, "unit_amount_micros": 120000}, {"up_to": 50000, "unit_amount_micros": 100000},
        {"up_to": None, "unit_amount_micros": 90000}]
    assert [t["unit_amount_cents"] for t in std["tiers"]] == [12, 10, 9]  # legacy field until frontend Task 7
    assert std["collection"] == {"method": "charge_automatically", "days_until_due": None}
    assert std["version"] == 1 and std["platform_fee_cents"] == 50000
    assert std["stripe"] == {"product_id": None, "platform_price_id": "price_platform", "metered_price_id": "price_std"}
    assert prem["stripe"]["metered_price_id"] == "price_prem"


def test_first_plan_requires_unit(api, acme, db, fake_stripe):
    db.get(Tenant, acme.tenant_id).usage_unit = None  # a fresh registration has not picked a unit
    db.commit()
    no_unit = {k: v for k, v in GROWTH.items() if k != "unit"}
    r = api.post("/api/v1/plans", json=no_unit)
    assert r.status_code == 422 and _message(r) == "Choose a unit for your first plan."
    assert fake_stripe.calls == []
    assert api.post("/api/v1/plans", json={**no_unit, "unit": "requests"}).status_code == 201
    db.expire_all()
    assert db.get(Tenant, acme.tenant_id).usage_unit == "requests"
    assert kwargs_of_meter(fake_stripe) == {"event_name": "mp_usage_acme_legal_x7k2", "display_name": "MarginPulse requests"}


def test_custom_unit_sets_label(api, acme, db, fake_stripe):
    db.get(Tenant, acme.tenant_id).usage_unit = None
    db.commit()
    r = api.post("/api/v1/plans", json=_plan("Docs", unit="custom", unit_label="page",
                                             tiers=[{"up_to_display": None, "unit_amount_micros": 50_000}]))
    assert r.status_code == 201
    db.expire_all()
    tenant = db.get(Tenant, acme.tenant_id)
    assert (tenant.usage_unit, tenant.unit_label) == ("custom", "page")
    assert kwargs_of_meter(fake_stripe)["display_name"] == "MarginPulse pages"
    [metered] = _prices(fake_stripe, "metered")
    assert metered["spec"]["tiers"] == [{"up_to": None, "unit_amount_decimal": "5"}]
    body = api.get("/api/v1/plans").json()
    assert (body["unit"], body["unit_label"], body["per"], body["price_suffix"]) == ("custom", "page", 1, "/page")
    r = api.post("/api/v1/plans", json=_plan("Boxes", unit="custom", unit_label="box"))
    assert r.status_code == 409 and _message(r) == "Your unit is already pages."


def test_unit_label_is_validated(api, acme):
    r = api.post("/api/v1/plans", json=_plan("Docs", unit="custom", unit_label="Page!"))
    assert r.status_code == 422


def test_unit_cannot_change(api, acme, fake_stripe):
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 201
    calls = len(fake_stripe.calls)
    r = api.post("/api/v1/plans", json=_plan("Scale", unit="requests"))
    assert r.status_code == 409 and _message(r) == "Your unit is already tokens."
    assert len(fake_stripe.calls) == calls  # rejected before any Stripe call
    later = {k: v for k, v in _plan("Scale").items() if k != "unit"}  # later plans may omit the unit
    assert api.post("/api/v1/plans", json=later).status_code == 201
    assert api.post("/api/v1/plans", json=_plan("Pro", unit="tokens")).status_code == 201  # same unit is fine


def test_at_most_three_plans(api, acme, db):
    for name in ("Growth", "Scale", "Pro"):
        assert api.post("/api/v1/plans", json=_plan(name)).status_code == 201
    r = api.post("/api/v1/plans", json=_plan("Enterprise"))
    assert r.status_code == 409 and _message(r) == "A company can have at most 3 plans."
    assert len(db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == TID)).all()) == 3


def test_duplicate_name_is_checked_before_the_plan_cap(api, acme):
    for name in ("Growth", "Scale", "Pro"):
        assert api.post("/api/v1/plans", json=_plan(name)).status_code == 201
    r = api.post("/api/v1/plans", json=_plan("Growth"))
    assert r.status_code == 409 and _message(r) == "A plan named Growth already exists."


def test_same_plan_key_conflicts(api, acme, fake_stripe):
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 201
    calls = len(fake_stripe.calls)
    r = api.post("/api/v1/plans", json=_plan("growth!"))
    assert r.status_code == 409 and _message(r) == "A plan named Growth already exists."
    assert len(fake_stripe.calls) == calls


@pytest.mark.parametrize("tiers", [
    [{"up_to_display": 1000, "unit_amount_micros": 10}],
    [{"up_to_display": None, "unit_amount_micros": 10}, {"up_to_display": 1000, "unit_amount_micros": 10}],
    [{"up_to_display": None, "unit_amount_micros": 10}, {"up_to_display": None, "unit_amount_micros": 10}],
    [{"up_to_display": 1000, "unit_amount_micros": 10}, {"up_to_display": 500, "unit_amount_micros": 10},
     {"up_to_display": None, "unit_amount_micros": 10}],
    [{"up_to_display": 1000, "unit_amount_micros": 10}, {"up_to_display": 1000, "unit_amount_micros": 10},
     {"up_to_display": None, "unit_amount_micros": 10}],
])
def test_tiers_must_end_unlimited(api, acme, fake_stripe, tiers):
    r = api.post("/api/v1/plans", json=_plan("Growth", tiers=tiers))
    assert r.status_code == 422 and _message(r) == TIERS_RULE
    assert fake_stripe.calls == []


@pytest.mark.parametrize("over", [
    {"tiers": []},
    {"tiers": [{"up_to_display": i * 10, "unit_amount_micros": 1} for i in range(1, 6)]
              + [{"up_to_display": None, "unit_amount_micros": 1}]},  # 6 tiers
    {"tiers": [{"up_to_display": 0, "unit_amount_micros": 1}, {"up_to_display": None, "unit_amount_micros": 1}]},
    {"tiers": [{"up_to_display": None, "unit_amount_micros": -1}]},
    {"tiers": [{"up_to_display": None, "unit_amount_micros": 10_000_000_001}]},
    {"platform_fee_cents": -1}, {"platform_fee_cents": 10_000_001},
    {"name": ""}, {"name": "x" * 61}, {"unit": "seconds"},
    {"collection": {"method": "send_invoice", "days_until_due": 91}},
])
def test_plan_body_limits(api, acme, fake_stripe, over):
    assert api.post("/api/v1/plans", json={**GROWTH, **over}).status_code == 422
    assert fake_stripe.calls == []


@pytest.mark.parametrize("over", [
    {"tiers": [{"up_to_display": 1000, "unit_amount_micros": 2000}, {"up_to_display": None, "unit_amount_micros": -1}]},
    {"tiers": [{"up_to_display": 1000, "unit_amount_micros": -2000}, {"up_to_display": None, "unit_amount_micros": 1500}]},
    {"platform_fee_cents": -1},
])
def test_negative_amounts_rejected_before_stripe(api, acme, fake_stripe, db, over):
    """Money is never negative: create and edit both answer 422 before any Stripe call (money helpers don't guard)."""
    assert api.post("/api/v1/plans", json=_plan("Growth", **over)).status_code == 422
    assert fake_stripe.calls == []
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 201
    fake_stripe.calls.clear()
    assert api.put("/api/v1/plans/growth", json=_plan("Growth", **over)).status_code == 422
    assert fake_stripe.calls == []
    db.expire_all()
    assert db.get(PricingPlan, (TID, "growth")).version == 1


def test_fee_zero_creates_no_fee_price(api, acme, fake_stripe):
    r = api.post("/api/v1/plans", json=_plan("Free", platform_fee_cents=0))
    assert r.status_code == 201 and r.json()["stripe"]["platform_price_id"] is None
    assert _prices(fake_stripe, "licensed") == [] and len(_prices(fake_stripe, "metered")) == 1


def test_send_invoice_plan_defaults_30_days(api, acme, db):
    r = api.post("/api/v1/plans", json=_plan("Growth", collection={"method": "send_invoice"}))
    assert r.status_code == 201 and r.json()["collection"] == {"method": "send_invoice", "days_until_due": 30}
    r = api.post("/api/v1/plans", json=_plan("Scale", collection={"method": "send_invoice", "days_until_due": 45}))
    assert r.json()["collection"] == {"method": "send_invoice", "days_until_due": 45}
    r = api.post("/api/v1/plans", json=_plan("Card", collection={"method": "charge_automatically", "days_until_due": 45}))
    assert r.json()["collection"] == {"method": "charge_automatically", "days_until_due": None}
    db.expire_all()
    plan = db.get(PricingPlan, (TID, "growth"))
    assert (plan.collection_method, plan.days_until_due) == ("send_invoice", 30)


def test_plan_key_for():
    assert plan_key_for("Growth") == "growth"
    assert plan_key_for("  Pro Plus! 2026 ") == "pro_plus_2026"
    assert plan_key_for("Ünïcode—Plan") == "n_code_plan"
    assert plan_key_for("!!!") == "plan"
    key = plan_key_for("A very long plan name that keeps going and going")
    assert len(key) <= 30 and key == key.strip("_") and set(key) <= set("abcdefghijklmnopqrstuvwxyz0123456789_")


def test_edit_creates_new_prices_and_archives_old(api, acme, fake_stripe, db):
    v1 = api.post("/api/v1/plans", json=GROWTH).json()["stripe"]
    fake_stripe.calls.clear()
    edit = _plan("Growth Plus", platform_fee_cents=2000, collection={"method": "send_invoice"},
                 tiers=[{"up_to_display": 2000000, "unit_amount_micros": 1800}, {"up_to_display": None, "unit_amount_micros": 1200}])
    r = api.put("/api/v1/plans/growth", json=edit)
    assert r.status_code == 200
    body = r.json()
    assert (body["plan_key"], body["name"], body["version"], body["platform_fee_cents"]) == ("growth", "Growth Plus", 2, 2000)
    assert body["collection"] == {"method": "send_invoice", "days_until_due": 30}
    assert {kw["lookup_key"] for m, kw in fake_stripe.calls if m == "ensure_price"} == {
        "mp_acme_legal_x7k2_growth_fee_v2", "mp_acme_legal_x7k2_growth_usage_v2"}
    [metered] = _prices(fake_stripe, "metered")
    assert metered["spec"]["tiers"] == [{"up_to": 2000000, "unit_amount_decimal": "0.00018"},
                                        {"up_to": None, "unit_amount_decimal": "0.00012"}]
    assert ("ensure_product", {"product_id": "mp_acme_legal_x7k2_growth", "name": "Growth Plus"}) in fake_stripe.calls
    archived = [kw["price_id"] for m, kw in fake_stripe.calls if m == "archive_price"]
    assert sorted(archived) == sorted([v1["platform_price_id"], v1["metered_price_id"]])
    assert fake_stripe.archived == {v1["platform_price_id"], v1["metered_price_id"]}
    # every Stripe call (new prices first, then archiving) happens before the row changes
    names = [m for m, _ in fake_stripe.calls]
    assert names.index("archive_price") > max(i for i, n in enumerate(names) if n == "ensure_price")
    assert body["stripe"]["metered_price_id"] == fake_stripe.prices["mp_acme_legal_x7k2_growth_usage_v2"]
    assert body["stripe"]["metered_price_id"] != v1["metered_price_id"]

    db.expire_all()
    plan = db.get(PricingPlan, (TID, "growth"))
    assert plan.version == 2 and plan.tiers_json[0] == {"up_to": 2000000, "unit_amount_micros": 1800}
    assert plan.previous_prices == [{
        "version": 1, "metered_price_id": v1["metered_price_id"], "platform_price_id": v1["platform_price_id"],
        "tiers": [{"up_to": 1000000, "unit_amount_micros": 2000}, {"up_to": None, "unit_amount_micros": 1500}],
        "platform_fee_cents": 1000}]
    audit = db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == TID, AuditEvent.action == "plan.updated")).one()
    assert json.loads(audit.details_json) == {"plan_key": "growth", "version": 2, "metered_price_id": body["stripe"]["metered_price_id"]}

    v2 = body["stripe"]
    assert api.put("/api/v1/plans/growth", json=_plan("Growth Plus", platform_fee_cents=0)).json()["version"] == 3
    db.expire_all()
    plan = db.get(PricingPlan, (TID, "growth"))
    assert plan.stripe_platform_price_id is None and [p["version"] for p in plan.previous_prices] == [1, 2]
    assert {v2["platform_price_id"], v2["metered_price_id"]} <= fake_stripe.archived


def test_edit_unknown_plan_is_404(api, acme, tenant):
    assert api.put("/api/v1/plans/growth", json=GROWTH).status_code == 404
    assert api.put("/api/v1/plans/standard", json=GROWTH).status_code == 404  # Aurva's plan is not Acme's


def test_edit_cannot_change_unit(api, acme):
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 201
    r = api.put("/api/v1/plans/growth", json=_plan("Growth", unit="minutes"))
    assert r.status_code == 409 and _message(r) == "Your unit is already tokens."


def _metered_fails_once(monkeypatch, fake, exc=None):
    """The metered price fails once, after the fee price already exists in Stripe (a partial failure)."""
    real, state = fake.ensure_price, {"failed": False}

    def ensure_price(**kwargs):
        if kwargs["spec"]["type"] == "metered" and not state["failed"]:
            state["failed"] = True
            raise exc or stripe.APIConnectionError("network down")
        return real(**kwargs)
    monkeypatch.setattr(fake, "ensure_price", ensure_price)


FEE_V1 = "mp_acme_legal_x7k2_growth_fee_v1"
USAGE_V1 = "mp_acme_legal_x7k2_growth_usage_v1"


def test_stripe_failure_writes_nothing_and_retry_is_idempotent(api, acme, fake_stripe, db, monkeypatch):
    _metered_fails_once(monkeypatch, fake_stripe, stripe.InvalidRequestError("No such key: sk_test_acme", None))
    r = api.post("/api/v1/plans", json=GROWTH)
    assert r.status_code == 502 and _message(r) == "Stripe could not save this plan."
    assert "sk_test" not in r.text
    db.expire_all()
    assert db.get(PricingPlan, (TID, "growth")) is None
    assert db.get(MarginPolicy, TID).stripe_meter_id is None
    assert db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == TID, AuditEvent.action == "plan.created")).all() == []
    fee_v1 = fake_stripe.prices[FEE_V1]  # made before the metered price failed

    r = api.post("/api/v1/plans", json=GROWTH)  # identical retry: the fee price is reused
    assert r.status_code == 201 and r.json()["stripe"]["platform_price_id"] == fee_v1
    products = [kw["product_id"] for m, kw in fake_stripe.calls if m == "ensure_product"]
    assert products == ["mp_acme_legal_x7k2_growth", "mp_acme_legal_x7k2_growth"]
    assert sorted(fake_stripe.prices) == [FEE_V1, USAGE_V1] and len(fake_stripe.price_specs) == 2
    assert fake_stripe.archived == set()
    db.expire_all()
    assert db.get(PricingPlan, (TID, "growth")).stripe_metered_price_id == fake_stripe.prices[USAGE_V1]


def test_retry_with_a_changed_fee_gets_a_new_fee_price(api, acme, fake_stripe, db, monkeypatch):
    _metered_fails_once(monkeypatch, fake_stripe)
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 502
    stale = fake_stripe.prices[FEE_V1]
    assert fake_stripe.price_specs[stale]["unit_amount"] == 1000

    r = api.post("/api/v1/plans", json=_plan("Growth", platform_fee_cents=2000))
    assert r.status_code == 201
    fee = r.json()["stripe"]["platform_price_id"]
    assert fee != stale and fake_stripe.price_specs[fee]["unit_amount"] == 2000
    assert fake_stripe.prices[FEE_V1] == fee and stale in fake_stripe.archived  # lookup key moved, stale archived
    db.expire_all()
    plan = db.get(PricingPlan, (TID, "growth"))
    assert (plan.platform_fee_cents, plan.stripe_platform_price_id) == (2000, fee)


def test_edit_never_reuses_a_stale_uncommitted_v2_price(api, acme, fake_stripe, db):
    api.post("/api/v1/plans", json=GROWTH)
    # An earlier edit died between Stripe and the commit, leaving a v2 metered price with other tiers.
    stale = fake_stripe.ensure_price(
        lookup_key="mp_acme_legal_x7k2_growth_usage_v2", product_name="Growth",
        spec={"type": "metered", "meter_event_name": "mp_usage_acme_legal_x7k2", "interval": "month",
              "product": "mp_acme_legal_x7k2_growth", "tiers": [{"up_to": None, "unit_amount_decimal": "0.0009"}],
              "fingerprint": "ffffffffffffffff"})
    edit = _plan("Growth", tiers=[{"up_to_display": None, "unit_amount_micros": 1800}])
    r = api.put("/api/v1/plans/growth", json=edit)
    assert r.status_code == 200 and r.json()["version"] == 2
    metered = r.json()["stripe"]["metered_price_id"]
    assert metered != stale and stale in fake_stripe.archived
    assert fake_stripe.price_specs[metered]["tiers"] == [{"up_to": None, "unit_amount_decimal": "0.00018"}]
    assert fake_stripe.prices["mp_acme_legal_x7k2_growth_usage_v2"] == metered


def test_edit_stripe_failure_keeps_the_current_version(api, acme, fake_stripe, db, monkeypatch):
    v1 = api.post("/api/v1/plans", json=GROWTH).json()
    _metered_fails_once(monkeypatch, fake_stripe)
    r = api.put("/api/v1/plans/growth", json=_plan("Growth", platform_fee_cents=2000))
    assert r.status_code == 502 and _message(r) == "Stripe could not save this plan."
    assert fake_stripe.archived == set()  # the live version's prices are untouched by a failed edit
    db.expire_all()
    plan = db.get(PricingPlan, (TID, "growth"))
    assert (plan.version, plan.platform_fee_cents, plan.previous_prices) == (1, 1000, None)
    assert plan.stripe_metered_price_id == v1["stripe"]["metered_price_id"]
    fee_v2 = fake_stripe.prices["mp_acme_legal_x7k2_growth_fee_v2"]
    r = api.put("/api/v1/plans/growth", json=_plan("Growth", platform_fee_cents=2000))
    assert r.json()["version"] == 2 and r.json()["stripe"]["platform_price_id"] == fee_v2  # the retry reused it
    assert fake_stripe.archived == {v1["stripe"]["platform_price_id"], v1["stripe"]["metered_price_id"]}


def test_old_prices_are_archived_after_the_commit_best_effort(api, acme, fake_stripe, db, caplog):
    v1 = api.post("/api/v1/plans", json=GROWTH).json()["stripe"]
    seen = []
    real = fake_stripe.archive_price

    def archive_price(price_id):
        db.expire_all()
        seen.append(db.get(PricingPlan, (TID, "growth")).version)  # what is committed when Stripe archives
        return real(price_id)
    fake_stripe.archive_price = archive_price
    fake_stripe.fail_next["archive_price"] = stripe.APIConnectionError("network down: sk_test_acme")
    with caplog.at_level(logging.WARNING, logger="app.plans"):
        r = api.put("/api/v1/plans/growth", json=_plan("Growth", platform_fee_cents=2000))
    assert r.status_code == 200 and r.json()["version"] == 2
    assert seen == [2, 2]  # both archives ran after v2 was committed
    assert fake_stripe.archived == {v1["metered_price_id"]}  # the fee archive failed; the next one still ran
    assert "APIConnectionError" in caplog.text and "sk_test" not in caplog.text
    db.expire_all()
    assert db.get(PricingPlan, (TID, "growth")).version == 2


def test_stripe_errors_log_type_only_and_bugs_log_a_traceback(api, acme, fake_stripe, caplog, monkeypatch):
    fake_stripe.fail_next["ensure_meter"] = stripe.AuthenticationError("Invalid API Key provided: sk_test_acme")
    with caplog.at_level(logging.WARNING, logger="app.plans"):
        assert api.post("/api/v1/plans", json=GROWTH).status_code == 502
    [record] = [r for r in caplog.records if r.name == "app.plans"]
    assert "AuthenticationError" in record.getMessage() and record.exc_info is None and "sk_test" not in caplog.text
    caplog.clear()
    fake_stripe.fail_next["ensure_meter"] = ValueError("a bug")
    with caplog.at_level(logging.WARNING, logger="app.plans"):
        r = api.post("/api/v1/plans", json=GROWTH)
    assert r.status_code == 502 and _message(r) == "Stripe could not save this plan."
    [record] = [r for r in caplog.records if r.name == "app.plans"]
    assert record.exc_info is not None and record.exc_info[0] is ValueError


def test_seeded_tenant_cannot_use_plan_builder(api, tenant, fake_stripe):
    api.login("finance@aurva.example")
    for r in (api.post("/api/v1/plans", json=GROWTH), api.put("/api/v1/plans/standard", json=GROWTH)):
        assert r.status_code == 409 and _message(r) == SEEDED
    assert fake_stripe.calls == []


def test_plan_builder_needs_a_finance_admin_session(api, acme):
    r = api.post("/api/v1/plans", json=GROWTH, headers={"X-API-Key": SELFSERVE_API_KEY})
    assert r.status_code == 403


def test_plans_are_tenant_scoped(api, tenant, acme):
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 201
    assert [p["plan_key"] for p in api.get("/api/v1/plans").json()["plans"]] == ["growth"]
    api.login("finance@aurva.example")
    body = api.get("/api/v1/plans").json()
    assert [p["plan_key"] for p in body["plans"]] == ["standard", "premium"] and "growth" not in str(body)


def test_growth_fixture(api, growth):
    api.login("finance@acme.example")
    [plan] = api.get("/api/v1/plans").json()["plans"]
    assert plan["stripe"] == {"product_id": "mp_acme_legal_x7k2_growth", "platform_price_id": "price_growth_fee",
                              "metered_price_id": "price_growth_usage"}
    assert plan["tiers"] == [{"up_to": 1000000, "unit_amount_micros": 2000}, {"up_to": None, "unit_amount_micros": 1500}]
    assert growth.plan.platform_fee_cents == 1000 and growth.tenant_id == TID


def test_setup_status_aurva_strings_unchanged(api, tenant, db):
    api.login("finance@aurva.example")
    checks = _checks(api)
    assert checks["meter"] == {"key": "meter", "ok": True, "detail": "Meter voice_minutes connected"}
    assert checks["plans"] == {"key": "plans", "ok": True, "detail": "Standard, Premium synced"}
    db.get(MarginPolicy, "aurva").stripe_meter_id = None
    db.get(PricingPlan, ("aurva", "premium")).stripe_metered_price_id = None
    db.commit()
    checks = _checks(api)
    assert checks["meter"] == {"key": "meter", "ok": False, "detail": "Meter voice_minutes not found — run make stripe-bootstrap"}
    assert checks["plans"] == {"key": "plans", "ok": False, "detail": "Run make stripe-bootstrap to create plans"}


def test_setup_status_selfserve_plan_checks(api, acme):
    checks = _checks(api)
    assert checks["meter"] == {"key": "meter", "ok": False, "detail": "Create your first plan to set up the meter"}
    assert checks["plans"] == {"key": "plans", "ok": False, "detail": "Create your first plan"}
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 201
    checks = _checks(api)
    assert checks["meter"] == {"key": "meter", "ok": True, "detail": "Meter mp_usage_acme_legal_x7k2 connected"}
    assert checks["plans"] == {"key": "plans", "ok": True, "detail": "1 plan synced"}
    assert api.post("/api/v1/plans", json=_plan("Scale")).status_code == 201
    assert _checks(api)["plans"]["detail"] == "2 plans synced"


def test_cost_weighted_plan_round_trips_and_validates(api, acme, fake_stripe):
    r = api.post("/api/v1/plans", json=_plan("Weighted", billing_basis="cost_weighted", target_margin_pct=60))
    assert r.status_code == 201
    item = next(p for p in api.get("/api/v1/plans").json()["plans"] if p["plan_key"] == "weighted")
    assert (item["billing_basis"], item["target_margin_pct"]) == ("cost_weighted", 60)
    assert api.post("/api/v1/plans", json=_plan("NoTarget", billing_basis="cost_weighted")).status_code == 422
    assert api.post("/api/v1/plans", json=_plan("Tiny", billing_basis="cost_weighted", target_margin_pct=1)).status_code == 422
    assert api.post("/api/v1/plans", json=_plan("Plain")).status_code == 201
    flat = next(p for p in api.get("/api/v1/plans").json()["plans"] if p["plan_key"] == "plain")
    assert (flat["billing_basis"], flat["target_margin_pct"]) == ("flat", None)
