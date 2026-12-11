import pytest

from app.config import settings
from app.models import AuditEvent, DealRequest, PricingPlan, Tenant
from app.money import Tier, tiers_to_json
from tests.conftest import connect_key
from tests.fakes import kwargs_of


def _scale(db, tid):
    db.add(PricingPlan(tenant_id=tid, plan_key="scale", name="Scale", platform_fee_cents=5000,
                       tiers_json=tiers_to_json([Tier(None, 1_000)]), stripe_platform_price_id="price_scale_fee",
                       stripe_metered_price_id="price_scale_usage"))
    db.commit()


def _deal(api, growth, **body):
    api.login("finance@acme.example")
    payload = {"end_customer_id": growth.customer.id, "kind": "discount", "percent_off": 10, "duration": "forever"}
    payload.update(body)
    r = api.post("/api/v1/deals", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _quote(api, deal_id):
    return api.post(f"/api/v1/deals/{deal_id}/quote")


def test_discount_quote_has_plan_prices_and_coupon(api, growth, fake_stripe):
    deal = _deal(api, growth)
    assert deal["stripe_quote_id"] is None and deal["quote_pdf_url"] is None
    r = _quote(api, deal["id"])
    assert r.status_code == 200
    deal = r.json()
    q = fake_stripe.quotes[deal["stripe_quote_id"]]
    assert q["price_ids"] == ["price_growth_fee"] and q["metered_price_ids"] == ["price_growth_usage"]
    assert q["coupon_id"] == "coupon_1" and q["customer"] == "cus_acme1" and q["finalized"] is True
    assert q["description"].startswith("Usage tiers: ")
    assert deal["quote_pdf_url"] == f"/api/v1/deals/{deal['id']}/quote/pdf"


def test_reprice_quote_uses_new_plan_prices(api, growth, db, fake_stripe):
    _scale(db, growth.tenant_id)
    deal = _deal(api, growth, kind="reprice", plan_key="scale", percent_off=None, duration=None)
    assert deal["status"] in ("applied", "overridden")
    q = fake_stripe.quotes[_quote(api, deal["id"]).json()["stripe_quote_id"]]
    assert q["price_ids"] == ["price_scale_fee"] and q["metered_price_ids"] == ["price_scale_usage"]
    assert q["coupon_id"] is None


def test_blocked_deal_cannot_be_quoted(api, growth, db):
    deal = _deal(api, growth)
    row = db.get(DealRequest, deal["id"])
    row.status = "blocked"
    db.commit()
    r = _quote(api, deal["id"])
    assert r.status_code == 409 and r.json()["error"]["message"] == "Only applied changes can be quoted."


def test_quote_is_idempotent(api, growth, fake_stripe, db):
    deal = _deal(api, growth)
    first = _quote(api, deal["id"]).json()["stripe_quote_id"]
    assert _quote(api, deal["id"]).json()["stripe_quote_id"] == first
    assert [n for n, _ in fake_stripe.calls if n == "create_quote"] == ["create_quote"]
    assert db.query(AuditEvent).filter_by(action="deal.quote_created").count() == 1


def test_quote_pdf_streams_bytes(api, growth):
    deal = _deal(api, growth)
    assert api.get(f"/api/v1/deals/{deal['id']}/quote/pdf").status_code == 409  # no quote yet
    _quote(api, deal["id"])
    r = api.get(f"/api/v1/deals/{deal['id']}/quote/pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF-")
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"] == f'inline; filename="quote-{deal["id"]}.pdf"'


def test_quote_is_tenant_scoped_and_flagged(api, growth, tenant, monkeypatch):
    deal = _deal(api, growth)
    _quote(api, deal["id"])
    api.post("/api/v1/auth/logout")
    api.login("finance@aurva.example")
    assert _quote(api, deal["id"]).status_code == 404
    assert api.get(f"/api/v1/deals/{deal['id']}/quote/pdf").status_code == 404
    api.post("/api/v1/auth/logout")
    api.login("finance@acme.example")
    monkeypatch.setattr(settings, "feature_quotes", False)
    assert _quote(api, deal["id"]).status_code == 404
    assert api.get(f"/api/v1/deals/{deal['id']}/quote/pdf").status_code == 404


def test_tier_line_is_plain_and_unit_aware(growth):
    from app.quotes import tier_line
    from app.units import unit_spec
    assert tier_line(growth.plan, unit_spec("tokens")) == \
        "first 1,000,000 tokens $0.002/1K tokens, then $0.0015/1K tokens"


def _no_fee(db, tid, plan_key="growth"):
    plan = db.get(PricingPlan, (tid, plan_key))
    plan.platform_fee_cents, plan.stripe_platform_price_id = 0, None  # a usage-only (metered-only) plan
    db.commit()


def _cheap_usage(db, ec):
    """1,000,000 tokens costing $0.0005/1K: without a fee, the margin floor then allows the change."""
    from datetime import datetime, timezone
    from app.models import Call
    db.add(Call(tenant_id=ec.tenant_id, end_customer_id=ec.id, call_id="u1",
                started_at=datetime(2026, 12, 11, tzinfo=timezone.utc), duration_seconds=0,
                billable_minutes=1_000_000, unit="tokens", raw_quantity=1_000_000, costs_json={"llm": 500_000},
                cost_total_micros=500_000, payload_hash="0" * 64, prev_hash="0" * 64, row_hash="0" * 64))
    db.commit()


def test_metered_only_plan_quote_has_usage_price_and_coupon(api, growth, db, fake_stripe):
    _no_fee(db, growth.tenant_id)
    _cheap_usage(db, growth.customer)
    deal = _deal(api, growth)
    r = _quote(api, deal["id"])
    assert r.status_code == 200, r.text
    q = fake_stripe.quotes[r.json()["stripe_quote_id"]]
    assert q["price_ids"] == [] and q["metered_price_ids"] == ["price_growth_usage"]
    assert q["coupon_id"] == "coupon_1"


def test_plan_without_metered_price_cannot_be_quoted(api, growth, db, fake_stripe):
    deal = _deal(api, growth)
    db.get(PricingPlan, (growth.tenant_id, "growth")).stripe_metered_price_id = None
    db.commit()
    r = _quote(api, deal["id"])
    assert r.status_code == 409 and r.json()["error"]["message"] == "The plan has no Stripe prices yet."
    assert not any(n == "create_quote" for n, _ in fake_stripe.calls)


def test_fee_plan_missing_its_fee_price_cannot_be_quoted(api, growth, db, fake_stripe):
    deal = _deal(api, growth)
    db.get(PricingPlan, (growth.tenant_id, "growth")).stripe_platform_price_id = None  # fee 1000¢, no Stripe price
    db.commit()
    r = _quote(api, deal["id"])
    assert r.status_code == 409
    assert r.json()["error"]["message"] == "This plan's fee price is missing in Stripe. Save the plan again."
    assert not any(n == "create_quote" for n, _ in fake_stripe.calls)


def _lite(db, tid):
    db.add(PricingPlan(tenant_id=tid, plan_key="lite", name="Lite", platform_fee_cents=0,
                       tiers_json=tiers_to_json([Tier(None, 3_000)]), stripe_metered_price_id="price_lite_usage"))
    db.commit()


def test_reprice_to_a_no_fee_plan_schedules_and_quotes_only_its_usage_price(api, growth, db, fake_stripe):
    _lite(db, growth.tenant_id)
    _cheap_usage(db, growth.customer)
    deal = _deal(api, growth, kind="reprice", plan_key="lite", percent_off=None, duration=None)
    assert deal["status"] in ("applied", "overridden")
    sched = kwargs_of(fake_stripe, "schedule_plan_change")
    assert sched["new_price_ids"] == ["price_lite_usage"]
    q = fake_stripe.quotes[_quote(api, deal["id"]).json()["stripe_quote_id"]]
    assert q["price_ids"] == [] and q["metered_price_ids"] == ["price_lite_usage"] and q["coupon_id"] is None


def test_reprice_to_a_fee_plan_missing_its_fee_price_is_refused(api, growth, db, fake_stripe):
    _scale(db, growth.tenant_id)
    db.get(PricingPlan, (growth.tenant_id, "scale")).stripe_platform_price_id = None  # fee 5000¢, no Stripe price
    db.commit()
    api.login("finance@acme.example")
    r = api.post("/api/v1/deals", json={"end_customer_id": growth.customer.id, "kind": "reprice", "plan_key": "scale"})
    assert r.status_code == 409
    assert r.json()["error"]["message"] == "This plan's fee price is missing in Stripe. Save the plan again."
    assert not any(n == "schedule_plan_change" for n, _ in fake_stripe.calls)
