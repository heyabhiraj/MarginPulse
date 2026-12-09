from app.catalog import DEMO_CUSTOMERS, ensure_catalog, seed_demo
from app.models import EndCustomer, MarginPolicy, PricingPlan
import pytest

def test_ensure_catalog_is_idempotent(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    keys = [k["lookup_key"] for n, k in fake_stripe.calls if n == "ensure_price"]
    assert sorted(set(keys)) == ["mp_minutes_premium_v1", "mp_minutes_standard_v1", "mp_platform_fee_v1"]
    std = db.get(PricingPlan, ("t2", "standard"))
    assert std.tiers_json == [{"up_to": 10000, "unit_amount_cents": 12}, {"up_to": 50000, "unit_amount_cents": 10}, {"up_to": None, "unit_amount_cents": 9}]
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
