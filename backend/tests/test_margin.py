from datetime import datetime, timezone

from tests.factories import add_calls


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


def test_detail_is_tenant_scoped(api, tenant):
    api.login("finance@aurva.example")
    assert api.get("/api/v1/margin/customers/not-mine").status_code == 404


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
