from datetime import datetime, timedelta, timezone

from app import money
from app.models import DealRequest, EndCustomer, MarginPolicy, PricingPlan
from tests.factories import add_calls, ts


def add_discount(db, ec, *, status="applied", duration="forever", percent_off=30):
    db.add(DealRequest(tenant_id=ec.tenant_id, end_customer_id=ec.id, kind="discount",
                       params_json={"percent_off": percent_off, "duration": duration},
                       requested_by="sales@aurva.example", requester_kind="user", status=status))
    db.commit()


def add_reprice(db, ec, *, effective_at, created_at, status="applied"):
    db.add(DealRequest(tenant_id=ec.tenant_id, end_customer_id=ec.id, kind="reprice",
                       params_json={"plan_key": "standard"}, requested_by="sales@aurva.example",
                       requester_kind="user", status=status, effective_at=effective_at, created_at=created_at))
    db.commit()


def add_dated_discount(db, ec, *, created_at):
    db.add(DealRequest(tenant_id=ec.tenant_id, end_customer_id=ec.id, kind="discount",
                       params_json={"percent_off": 30, "duration": "forever"},
                       requested_by="sales@aurva.example", requester_kind="user", status="applied",
                       created_at=created_at))
    db.commit()


def _r30_setup(db, tenant, api):
    bluefin = tenant.customers["bluefin"]
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    plan = tenant.plans[bluefin.plan_key]
    full = plan.platform_fee_cents + money.graduated_charge_cents(1_000, money.tiers_from_json(plan.tiers_json))
    return bluefin, full


def _utc(d):
    return datetime(2026, 12, d, tzinfo=timezone.utc)


def test_forever_discount_dropped_once_reprice_takes_effect(api, tenant, db):
    bluefin, full = _r30_setup(db, tenant, api)
    add_dated_discount(db, bluefin, created_at=_utc(1))
    add_reprice(db, bluefin, effective_at=datetime.fromtimestamp(bluefin.period_start, timezone.utc),
                created_at=_utc(2))
    assert _revenue(api, bluefin) == full == 62_000


def test_forever_discount_kept_while_reprice_is_pending(api, tenant, db):
    bluefin, full = _r30_setup(db, tenant, api)
    add_dated_discount(db, bluefin, created_at=_utc(1))
    add_reprice(db, bluefin, effective_at=datetime.fromtimestamp(bluefin.period_start + 86_400, timezone.utc),
                created_at=_utc(2))
    assert _revenue(api, bluefin) == money.apply_percent_off_cents(full, 30)


def test_discount_after_reprice_still_applies(api, tenant, db):
    bluefin, full = _r30_setup(db, tenant, api)
    add_reprice(db, bluefin, effective_at=datetime.fromtimestamp(bluefin.period_start - 86_400, timezone.utc),
                created_at=_utc(1))
    add_dated_discount(db, bluefin, created_at=_utc(2))
    assert _revenue(api, bluefin) == money.apply_percent_off_cents(full, 30)


def seed_period(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=40_120, cost_micros_per_min=125_000, calls=40)
    add_calls(db, tenant.customers["lantern"], minutes=60_050, cost_micros_per_min=45_000, calls=50)
    add_calls(db, tenant.customers["northwind"], minutes=18_010, cost_micros_per_min=55_000, calls=20)


def test_margin_list_matches_spec_numbers(api, tenant, db):
    seed_period(db, tenant); api.login("finance@aurva.example")
    body = api.get("/api/v1/margin/customers").json()
    rows = {r["external_ref"]: r for r in body["customers"]}
    assert rows["cc_bluefin"]["revenue_cents"] == 471_200 and rows["cc_bluefin"]["margin_bps"] == -643
    assert rows["cc_bluefin"]["status"] == "below_floor"
    assert rows["cc_lantern"]["margin_bps"] == 5908 and rows["cc_northwind"]["margin_bps"] == 6039
    assert [r["external_ref"] for r in body["customers"]][0] == "cc_bluefin"
    assert body["totals"]["minutes"] == 118_180 and body["totals"]["below_floor_count"] == 1


def test_cost_basis_falls_back_to_default(db, tenant):
    from app.margin import cost_basis
    from app.models import MarginPolicy
    add_calls(db, tenant.customers["bluefin"], minutes=120, cost_micros_per_min=125_000, calls=2)
    basis = cost_basis(db, tenant_id="aurva", end_customer_id=tenant.customers["bluefin"].id,
                       now=datetime(2026, 12, 20, tzinfo=timezone.utc), policy=db.get(MarginPolicy, "aurva"))
    assert (basis.micros_per_min, basis.minutes, basis.source) == (60_000, 120, "default")


def test_detail_is_tenant_scoped(api, tenant, db):
    api.login("finance@aurva.example")
    assert api.get("/api/v1/margin/customers/not-mine").status_code == 404
    db.add(MarginPolicy(tenant_id="other", enforcement_mode="enforce"))
    db.add(PricingPlan(tenant_id="other", plan_key="standard", name="Standard", platform_fee_cents=50_000,
                       tiers_json=tenant.plans["standard"].tiers_json, stripe_platform_price_id="p_o",
                       stripe_metered_price_id="m_o"))
    other = EndCustomer(tenant_id="other", external_ref="cc_other", name="Other Co", country="US",
                        plan_key="standard", stripe_customer_id="cus_other", stripe_subscription_id="sub_other",
                        period_start=ts("2026-12-10"), period_end=ts("2027-01-10"))
    db.add(other)
    db.commit()
    assert api.get(f"/api/v1/margin/customers/{other.id}").status_code == 404
    assert api.get(f"/api/v1/margin/customers/{tenant.customers['bluefin'].id}").status_code == 200


def test_no_usage_and_detail_shape(api, tenant, db):
    add_calls(db, tenant.customers["bluefin"], minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    body = api.get("/api/v1/margin/customers").json()
    rows = {r["external_ref"]: r for r in body["customers"]}
    assert rows["cc_lantern"]["status"] == "no_usage" and rows["cc_lantern"]["price_micros_per_min"] is None
    assert body["customers"][0]["external_ref"] == "cc_bluefin"
    assert body["customers"][-1]["status"] == "no_usage"
    assert len(body["latest_calls"]) == 5
    d = api.get(f"/api/v1/margin/customers/{tenant.customers['bluefin'].id}").json()
    assert d["basis"] == {"micros_per_min": 125_000, "minutes": 1_000, "source": "trailing_30d"}
    assert d["min_price_micros_per_min"] == 166_667
    assert len(d["recent_calls"]) == 5 and d["deals"] == []


def _revenue(api, ec):
    rows = {r["end_customer_id"]: r for r in api.get("/api/v1/margin/customers").json()["customers"]}
    return rows[ec.id]["revenue_cents"]


def test_applied_forever_discount_reduces_revenue(api, tenant, db):
    bluefin = tenant.customers["bluefin"]
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    assert _revenue(api, bluefin) == 62_000  # 50_000 fee + 1_000 min * 12c
    add_discount(db, bluefin)
    assert _revenue(api, bluefin) == money.apply_percent_off_cents(62_000, 30) == 43_400
    detail = api.get(f"/api/v1/margin/customers/{bluefin.id}").json()
    assert detail["revenue_cents"] == 43_400


def test_non_forever_or_unapplied_discounts_do_not_change_revenue(api, tenant, db):
    bluefin = tenant.customers["bluefin"]
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    add_discount(db, bluefin, duration="once")
    add_discount(db, bluefin, status="blocked")
    add_discount(db, bluefin, status="pending")
    assert _revenue(api, bluefin) == 62_000


def test_list_totals_policy_period_and_no_usage_revenue(api, tenant, db):
    seed_period(db, tenant); api.login("finance@aurva.example")
    body = api.get("/api/v1/margin/customers").json()
    from app.models import MarginPolicy
    policy = db.get(MarginPolicy, "aurva")
    revenue = 1_381_750  # 471_200 + 660_450 + 250_100
    cost = 40_120 * 125_000 + 60_050 * 45_000 + 18_010 * 55_000
    assert body["totals"]["revenue_cents"] == revenue
    assert body["totals"]["cost_micros"] == cost
    assert body["totals"]["margin_bps"] == money.margin_bps(revenue, cost)
    assert body["policy"] == {"floor_bps": policy.floor_bps, "enforcement_mode": "enforce"}
    assert body["period"] == {"start": ts("2026-12-10"), "end": ts("2027-01-10")}


def test_period_spans_earliest_start_and_latest_end(api, tenant, db):
    tenant.customers["bluefin"].period_start = ts("2026-12-01")
    tenant.customers["northwind"].period_end = ts("2027-01-20")
    db.commit()
    api.login("finance@aurva.example")
    body = api.get("/api/v1/margin/customers").json()
    assert body["period"] == {"start": ts("2026-12-01"), "end": ts("2027-01-20")}


def test_no_usage_row_revenue_is_platform_fee_only(api, tenant, db):
    add_calls(db, tenant.customers["bluefin"], minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    rows = {r["external_ref"]: r for r in api.get("/api/v1/margin/customers").json()["customers"]}
    lantern = rows["cc_lantern"]
    assert lantern["status"] == "no_usage" and lantern["revenue_cents"] == 50_000
    assert lantern["margin_bps"] is None and lantern["cost_micros_per_min"] is None


def test_per_minute_fields_and_cost_mix(api, tenant, db):
    bluefin = tenant.customers["bluefin"]
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5)  # 200 min per call
    api.login("finance@aurva.example")
    rows = {r["external_ref"]: r for r in api.get("/api/v1/margin/customers").json()["customers"]}
    r = rows["cc_bluefin"]
    total = 1_000 * 125_000
    assert r["revenue_cents"] == 62_000 and r["cost_micros"] == total
    assert r["price_micros_per_min"] == 62_000 * 10_000 // 1_000 == 620_000
    assert r["cost_micros_per_min"] == total // 1_000 == 125_000
    stt, llm, tts = total * 25 // 100, total * 25 // 100, total * 20 // 100
    assert r["cost_mix_micros_per_min"] == {
        "stt": stt // 1_000, "llm": llm // 1_000, "tts": tts // 1_000, "telephony": (total - stt - llm - tts) // 1_000}


def test_latest_calls_ordering_name_and_timestamp(api, tenant, db):
    base = datetime(2026, 12, 11, tzinfo=timezone.utc)
    for day in range(12):
        ec = tenant.customers["bluefin" if day % 2 else "lantern"]
        add_calls(db, ec, minutes=10, cost_micros_per_min=100_000, calls=1,
                  started_at=base + timedelta(days=day))
    api.login("finance@aurva.example")
    latest = api.get("/api/v1/margin/customers").json()["latest_calls"]
    assert len(latest) == 10
    stamps = [c["started_at"] for c in latest]
    assert stamps == sorted(stamps, reverse=True)
    assert [datetime.fromisoformat(x).replace(tzinfo=None) for x in stamps] == [
        (base + timedelta(days=d)).replace(tzinfo=None) for d in range(11, 1, -1)]
    assert all("T" in x for x in stamps)
    assert latest[0]["customer"] == "Bluefin Health" and latest[1]["customer"] == "Lantern Retail"
    assert set(latest[0]) == {"call_id", "customer", "started_at", "billable_minutes", "cost_total_micros"}
    assert latest[0]["billable_minutes"] == 10 and latest[0]["cost_total_micros"] == 1_000_000


def test_cost_basis_trailing_30d_boundary(db, tenant):
    from app.margin import cost_basis
    from app.models import MarginPolicy
    bluefin = tenant.customers["bluefin"]
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    cutoff = now - timedelta(days=30)
    add_calls(db, bluefin, minutes=500, cost_micros_per_min=999_000, calls=1, started_at=cutoff - timedelta(seconds=1))
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=1, started_at=cutoff + timedelta(seconds=1))
    basis = cost_basis(db, tenant_id="aurva", end_customer_id=bluefin.id, now=now, policy=db.get(MarginPolicy, "aurva"))
    assert (basis.micros_per_min, basis.minutes, basis.source) == (125_000, 1_000, "trailing_30d")


def test_period_filter_excludes_calls_before_period_start(api, tenant, db):
    bluefin = tenant.customers["bluefin"]
    add_calls(db, bluefin, minutes=700, cost_micros_per_min=500_000, calls=1,
              started_at=datetime(2026, 12, 9, 23, 59, tzinfo=timezone.utc))
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5,
              started_at=datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc))
    api.login("finance@aurva.example")
    rows = {r["external_ref"]: r for r in api.get("/api/v1/margin/customers").json()["customers"]}
    assert rows["cc_bluefin"]["minutes"] == 1_000 and rows["cc_bluefin"]["cost_micros"] == 125_000_000


def test_detail_returns_policy_and_stripe_customer_id(api, tenant):
    api.login("finance@aurva.example")
    body = api.get(f"/api/v1/margin/customers/{tenant.customers['bluefin'].id}").json()
    assert body["policy"] == {"floor_bps": 2500, "at_risk_band_bps": 500, "enforcement_mode": "enforce"}
    assert body["stripe_customer_id"] == "cus_bluefin"


def test_plans_endpoint_lists_tenant_plans(api, tenant):
    api.login("sales@aurva.example")
    resp = api.get("/api/v1/plans")
    assert resp.status_code == 200
    plans = resp.json()["plans"]
    assert [p["plan_key"] for p in plans] == ["standard", "premium"]
    std, prem = plans
    assert std["name"] == "Standard" and std["platform_fee_cents"] == 50_000
    assert std["tiers"] == [{"up_to": 10_000, "unit_amount_micros": 120_000, "unit_amount_cents": 12},
                            {"up_to": 50_000, "unit_amount_micros": 100_000, "unit_amount_cents": 10},
                            {"up_to": None, "unit_amount_micros": 90_000, "unit_amount_cents": 9}]
    assert [t["unit_amount_micros"] for t in prem["tiers"]] == [180_000, 160_000, 140_000]
    assert [t["unit_amount_cents"] for t in prem["tiers"]] == [18, 16, 14]   # legacy field kept for whole-cent tiers
    # Stripe ids are part of the plan item since the plan builder (self-serve spec §10: the Plans screen links them)
    assert std["stripe"] == {"product_id": None, "platform_price_id": "price_platform", "metered_price_id": "price_std"}


def test_plans_endpoint_is_tenant_scoped(api, tenant, db):
    db.add(PricingPlan(tenant_id="other", plan_key="enterprise", name="Other", platform_fee_cents=1,
                       tiers_json=[{"up_to": None, "unit_amount_micros": 10_000}]))
    db.commit()
    api.login("finance@aurva.example")
    keys = [p["plan_key"] for p in api.get("/api/v1/plans").json()["plans"]]
    assert keys == ["standard", "premium"]


def test_call_times_carry_utc(api, tenant, db):
    # SQLite hands back naive datetimes; the API must still say they are UTC (the dashboard renders local time).
    started = datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc)
    add_calls(db, tenant.customers["bluefin"], minutes=10, cost_micros_per_min=100_000, calls=1, started_at=started)
    api.login("finance@aurva.example")
    latest = api.get("/api/v1/margin/customers").json()["latest_calls"][0]["started_at"]
    recent = api.get(f"/api/v1/margin/customers/{tenant.customers['bluefin'].id}").json()["recent_calls"][0]["started_at"]
    for stamp in (latest, recent):
        parsed = datetime.fromisoformat(stamp)
        assert parsed.utcoffset() == timedelta(0) and parsed == started, stamp


# --- per display unit (Task 10) ---------------------------------------------------------------------------------

def _add_usage(db, ec, *, tokens, costs, started_at=None):
    from app.models import Call
    total = sum(costs.values())
    db.add(Call(tenant_id=ec.tenant_id, end_customer_id=ec.id, call_id="u1",
                started_at=started_at or datetime(2026, 12, 11, tzinfo=timezone.utc), duration_seconds=0,
                billable_minutes=tokens, unit="tokens", raw_quantity=tokens, costs_json=dict(costs),
                cost_total_micros=total, payload_hash="0" * 64, prev_hash="0" * 64, row_hash="0" * 64))
    db.commit()


def test_token_margin_per_1k(db, growth):
    from app.margin import customer_snapshot
    from app.units import unit_spec
    _add_usage(db, growth.customer, tokens=1_000_000, costs={"llm": 1_500_000})
    s = customer_snapshot(db, ec=growth.customer, policy=db.get(MarginPolicy, growth.tenant_id), plan=growth.plan,
                          unit=unit_spec("tokens"))
    assert (s.revenue_cents, s.cost_micros_per_min, s.price_micros_per_min, s.margin_bps) == (1200, 1500, 12000, 8750)


def test_cost_mix_uses_costs_json_components(db, selfserve):
    from app.margin import customer_snapshot
    from app.money import Tier, tiers_to_json
    from app.units import unit_spec
    plan = PricingPlan(tenant_id=selfserve.tenant_id, plan_key="growth", name="Growth", platform_fee_cents=0,
                       tiers_json=tiers_to_json([Tier(None, 2_000)]))
    _add_usage(db, selfserve.customer, tokens=1_000_000, costs={"llm": 1_000_000, "embedding": 500_000})
    s = customer_snapshot(db, ec=selfserve.customer, policy=db.get(MarginPolicy, selfserve.tenant_id), plan=plan,
                          unit=unit_spec("tokens"))
    assert s.cost_mix_micros_per_min == {"llm": 1000, "embedding": 500}


def test_cost_basis_per_unit(db, growth):
    from app.margin import cost_basis
    _add_usage(db, growth.customer, tokens=2_000_000, costs={"llm": 3_000_000})
    pol = db.get(MarginPolicy, growth.tenant_id)
    pol.min_basis_minutes = 1000
    basis = cost_basis(db, tenant_id=growth.tenant_id, end_customer_id=growth.customer.id,
                       now=datetime(2026, 12, 20, tzinfo=timezone.utc), policy=pol, per=1000)
    assert (basis.micros_per_min, basis.minutes, basis.source) == (1500, 2_000_000, "trailing_30d")


def test_margin_list_includes_unit(api, selfserve, growth):
    api.login("finance@acme.example")
    body = api.get("/api/v1/margin/customers").json()
    assert body["unit"] == {"unit": "tokens", "per": 1000, "price_suffix": "/1K tokens", "singular": "token",
                            "plural": "tokens"}
    detail = api.get(f"/api/v1/margin/customers/{growth.customer.id}").json()
    assert detail["unit"]["per"] == 1000


def test_aurva_margin_unit_is_minutes(api, tenant):
    api.login("finance@aurva.example")
    assert api.get("/api/v1/margin/customers").json()["unit"]["price_suffix"] == "/min"


def test_voice_row_written_with_explicit_none_costs_counts_as_voice(db, tenant):
    # costs_json=None must be stored as SQL NULL, not the JSON text 'null', or the row stops counting as voice.
    from sqlalchemy import text

    from app.margin import customer_snapshot
    from app.models import Call

    ec = tenant.customers["bluefin"]
    [call] = add_calls(db, ec, minutes=10, cost_micros_per_min=100_000, calls=1)
    call.costs_json = None
    db.commit()
    assert db.execute(text("SELECT costs_json IS NULL FROM calls WHERE id = :id"), {"id": call.id}).scalar_one() == 1
    assert db.query(Call).filter(Call.costs_json.is_(None)).count() == 1
    snap = customer_snapshot(db, ec=ec, policy=db.get(MarginPolicy, "aurva"),
                             plan=db.get(PricingPlan, ("aurva", "standard")))
    assert snap.cost_mix_micros_per_min == {"stt": 25_000, "llm": 25_000, "tts": 20_000, "telephony": 30_000}


def test_previous_period_window_is_the_period_before_the_current_one(api, tenant, db):
    """`?period=previous` is the billing period right before the current one: same length, ending where it starts."""
    seed_period(db, tenant); api.login("finance@aurva.example")
    current = api.get("/api/v1/margin/customers").json()
    previous = api.get("/api/v1/margin/customers?period=previous").json()
    assert previous["period"]["end"] == current["period"]["start"]
    assert (previous["period"]["end"] - previous["period"]["start"]
            == current["period"]["end"] - current["period"]["start"])
    assert previous["totals"]["minutes"] == 0  # the seeded calls are all in the current period
    assert api.get("/api/v1/margin/customers?period=bogus").status_code == 422


def test_explain_needs_a_key_and_a_customer_with_usage(api, tenant, db, monkeypatch):
    from app.config import settings
    bluefin, lantern = tenant.customers["bluefin"], tenant.customers["lantern"]
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    monkeypatch.setattr(settings, "gemini_api_key", None)
    assert api.post(f"/api/v1/margin/customers/{bluefin.id}/explain").status_code == 503
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    assert api.post(f"/api/v1/margin/customers/{lantern.id}/explain").status_code == 409
    assert api.post("/api/v1/margin/customers/not-mine/explain").status_code == 404


def test_explain_sends_only_aggregates_and_returns_the_text(api, tenant, db, monkeypatch):
    from app import explain
    from app.config import settings
    bluefin = tenant.customers["bluefin"]
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    seen = {}

    def fake(prompt):
        seen["prompt"] = prompt
        return "Bluefin is below the floor."

    monkeypatch.setattr(explain, "generate", fake)
    r = api.post(f"/api/v1/margin/customers/{bluefin.id}/explain")
    assert r.status_code == 200
    body = r.json()
    assert body["text"] == "Bluefin is below the floor."
    assert body["sent"]["cost_per_unit"] == "$0.1250" and body["sent"]["lowest_price_that_keeps_the_floor"] == "$0.1667"
    for private in ("Bluefin", bluefin.external_ref, bluefin.id, bluefin.stripe_customer_id):
        assert private not in seen["prompt"]


def test_explain_failure_is_a_502_not_a_crash(api, tenant, db, monkeypatch):
    from app import explain
    from app.config import settings
    bluefin = tenant.customers["bluefin"]
    add_calls(db, bluefin, minutes=1_000, cost_micros_per_min=125_000, calls=5)
    api.login("finance@aurva.example")
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")

    def boom(prompt):
        raise explain.ExplainUnavailable("upstream_failed")

    monkeypatch.setattr(explain, "generate", boom)
    assert api.post(f"/api/v1/margin/customers/{bluefin.id}/explain").status_code == 502


def test_generate_parses_gemini_and_hides_failures(monkeypatch):
    import httpx
    import pytest
    from app import explain
    from app.config import settings
    monkeypatch.setattr(settings, "gemini_api_key", "k")

    def ok(url, **kw):
        assert kw["headers"]["x-goog-api-key"] == "k" and "key=" not in url
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": " Hi. "}]}}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(explain.httpx, "post", ok)
    assert explain.generate("p") == "Hi."
    monkeypatch.setattr(explain.httpx, "post", lambda url, **kw: httpx.Response(
        200, json={"candidates": []}, request=httpx.Request("POST", url)))
    with pytest.raises(explain.ExplainUnavailable):
        explain.generate("p")
    monkeypatch.setattr(explain.httpx, "post", lambda url, **kw: httpx.Response(
        429, json={}, request=httpx.Request("POST", url)))
    with pytest.raises(explain.ExplainUnavailable):
        explain.generate("p")
