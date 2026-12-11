from app.catalog import DEMO_CUSTOMERS, ensure_catalog, seed_demo
from app.models import EndCustomer, MarginPolicy, PricingPlan
import pytest

def test_ensure_catalog_is_idempotent(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    keys = [k["lookup_key"] for n, k in fake_stripe.calls if n == "ensure_price"]
    assert sorted(set(keys)) == ["mp_minutes_premium_v1", "mp_minutes_standard_v1", "mp_platform_fee_v1"]
    std = db.get(PricingPlan, ("t2", "standard"))
    assert std.tiers_json == [{"up_to": 10000, "unit_amount_micros": 120000}, {"up_to": 50000, "unit_amount_micros": 100000}, {"up_to": None, "unit_amount_micros": 90000}]
    assert db.get(MarginPolicy, "t2").floor_bps == 2500 and db.get(MarginPolicy, "t2").enforcement_mode == "enforce"

def test_seed_demo_puts_three_customers_on_one_clock(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2")
    customers = seed_demo(db, fake_stripe, tenant_id="t2", now=1_796_860_800)
    assert {c.external_ref for c in customers} == {"cc_bluefin", "cc_lantern", "cc_northwind"}
    assert len({c.stripe_clock_id for c in customers}) == 1
    created = [k for n, k in fake_stripe.calls if n == "create_customer"]
    assert all(k["payment_method"] == "pm_card_visa" for k in created)
    with pytest.raises(ValueError, match="Demo already seeded"):
        seed_demo(db, fake_stripe, tenant_id="t2", now=1_796_860_800)

def test_seed_demo_addresses_are_outside_india_and_prices_wired(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2")
    customers = seed_demo(db, fake_stripe, tenant_id="t2", now=1_796_860_800)
    created = [k for n, k in fake_stripe.calls if n == "create_customer"]
    assert all(k["name"] and k["email"] and k["address"]["country"] in ("US", "GB") for k in created)
    assert len(DEMO_CUSTOMERS) == 3
    subs = [k for n, k in fake_stripe.calls if n == "create_subscription"]
    plat = db.get(PricingPlan, ("t2", "standard"))
    assert all(k["price_ids"] == [plat.stripe_platform_price_id] and k["metered_price_ids"] == [plat.stripe_metered_price_id] for k in subs)
    assert all(c.plan_key == "standard" and c.stripe_subscription_id and c.period_end > c.period_start for c in customers)


ADDRESSES = {
    "Bluefin Health": ("billing@bluefin.example", {"line1": "100 Harbor Way", "city": "Boston", "state": "MA", "postal_code": "02110", "country": "US"}),
    "Lantern Retail": ("billing@lantern.example", {"line1": "55 Market Street", "city": "Austin", "state": "TX", "postal_code": "78701", "country": "US"}),
    "Northwind Insurance": ("billing@northwind.example", {"line1": "12 King Street", "city": "Manchester", "postal_code": "M2 4LQ", "country": "GB"}),
}


def test_rerun_without_mode_keeps_enforce(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    ensure_catalog(db, fake_stripe, tenant_id="t2")
    assert db.get(MarginPolicy, "t2").enforcement_mode == "enforce"
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="shadow")
    assert db.get(MarginPolicy, "t2").enforcement_mode == "shadow"
    ensure_catalog(db, fake_stripe, tenant_id="t3")
    assert db.get(MarginPolicy, "t3").enforcement_mode == "shadow"


def test_catalog_values_are_pinned(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    prices = [k for n, k in fake_stripe.calls if n == "ensure_price"]
    assert len(prices) == 3
    plat = next(k for k in prices if k["lookup_key"] == "mp_platform_fee_v1")
    assert plat["spec"] == {"type": "licensed", "unit_amount": 50000, "interval": "month"}
    std_tiers = [{"up_to": 10000, "unit_amount_micros": 120000}, {"up_to": 50000, "unit_amount_micros": 100000}, {"up_to": None, "unit_amount_micros": 90000}]
    prem_tiers = [{"up_to": 10000, "unit_amount_micros": 180000}, {"up_to": 50000, "unit_amount_micros": 160000}, {"up_to": None, "unit_amount_micros": 140000}]
    std_stripe = [{"up_to": 10000, "unit_amount_decimal": "12"}, {"up_to": 50000, "unit_amount_decimal": "10"}, {"up_to": None, "unit_amount_decimal": "9"}]
    prem_stripe = [{"up_to": 10000, "unit_amount_decimal": "18"}, {"up_to": 50000, "unit_amount_decimal": "16"}, {"up_to": None, "unit_amount_decimal": "14"}]
    for key, tiers in (("mp_minutes_standard_v1", std_stripe), ("mp_minutes_premium_v1", prem_stripe)):
        spec = next(k for k in prices if k["lookup_key"] == key)["spec"]
        assert spec == {"type": "metered", "meter_event_name": "voice_minutes", "tiers": tiers, "interval": "month"}
    meters = [k for n, k in fake_stripe.calls if n == "ensure_meter"]
    assert meters == [{"event_name": "voice_minutes", "display_name": "Voice minutes"}]
    assert db.get(MarginPolicy, "t2").stripe_meter_id == fake_stripe.meters["voice_minutes"]
    std, prem = db.get(PricingPlan, ("t2", "standard")), db.get(PricingPlan, ("t2", "premium"))
    assert prem.tiers_json == prem_tiers and std.tiers_json == std_tiers
    assert std.platform_fee_cents == prem.platform_fee_cents == 50000
    assert std.stripe_platform_price_id == prem.stripe_platform_price_id == fake_stripe.prices["mp_platform_fee_v1"]
    assert std.stripe_metered_price_id == fake_stripe.prices["mp_minutes_standard_v1"]
    assert prem.stripe_metered_price_id == fake_stripe.prices["mp_minutes_premium_v1"]
    before = (dict(fake_stripe.meters), dict(fake_stripe.prices))
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    assert (fake_stripe.meters, fake_stripe.prices) == before
    assert db.query(PricingPlan).count() == 2 and db.query(MarginPolicy).count() == 1


def test_seed_demo_values_are_pinned(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2")
    now = 1_796_860_800
    customers = seed_demo(db, fake_stripe, tenant_id="t2", now=now)
    created = {k["name"]: k for n, k in fake_stripe.calls if n == "create_customer"}
    assert set(created) == set(ADDRESSES)
    for name, (email, address) in ADDRESSES.items():
        assert created[name]["email"] == email and created[name]["address"] == address
    clocks = [k for n, k in fake_stripe.calls if n == "create_test_clock"]
    assert len(clocks) == 1 and clocks[0]["frozen_time"] == now
    assert all(k["test_clock"] for k in created.values())
    by_ref = {c.external_ref: c for c in customers}
    assert (by_ref["cc_bluefin"].name, by_ref["cc_bluefin"].country) == ("Bluefin Health", "US")
    assert (by_ref["cc_lantern"].name, by_ref["cc_lantern"].country) == ("Lantern Retail", "US")
    assert (by_ref["cc_northwind"].name, by_ref["cc_northwind"].country) == ("Northwind Insurance", "GB")
    for c in customers:
        sub = fake_stripe.subscriptions[c.stripe_subscription_id]
        assert c.plan_key == "standard"
        assert (c.period_start, c.period_end) == (sub.period_start, sub.period_end) == (now, now + 30 * 86400)
        assert db.get(EndCustomer, c.id).stripe_customer_id == c.stripe_customer_id
