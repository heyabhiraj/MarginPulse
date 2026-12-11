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
