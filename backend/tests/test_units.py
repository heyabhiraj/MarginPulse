import json

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.catalog import ensure_catalog
from app.models import PricingPlan, Tenant
from app.units import UNITS, UnitSpec, billable_units, meter_event_name, tenant_unit, unit_spec

CENT_TIERS = [{"up_to": 10000, "unit_amount_cents": 12}, {"up_to": None, "unit_amount_cents": 9}]
NEW_COLUMNS = {"collection_method", "days_until_due", "stripe_product_id", "version", "previous_prices"}


def _migration_db(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path/'units.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    return cfg, create_engine(url)


def _insert_plan(engine, tiers):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pricing_plans (tenant_id, plan_key, name, tiers_json, platform_fee_cents, "
                          "stripe_metered_price_id, stripe_platform_price_id) VALUES ('aurva', 'standard', "
                          "'Standard', :tiers, 50000, 'price_std', 'price_platform')"), {"tiers": json.dumps(tiers)})


def test_migration_0008_converts_cent_tiers(tmp_path, monkeypatch):
    cfg, engine = _migration_db(tmp_path, monkeypatch)
    command.upgrade(cfg, "0007_tenants")
    _insert_plan(engine, CENT_TIERS)
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        row = conn.execute(text("SELECT tiers_json, collection_method, days_until_due, stripe_product_id, version, "
                                "previous_prices, platform_fee_cents FROM pricing_plans")).one()
    tiers = json.loads(row.tiers_json)
    assert tiers == [{"up_to": 10000, "unit_amount_micros": 120000}, {"up_to": None, "unit_amount_micros": 90000}]
    assert (row.collection_method, row.version) == ("charge_automatically", 1)
    assert (row.days_until_due, row.stripe_product_id, row.previous_prices) == (None, None, None)
    assert row.platform_fee_cents == 50000
    assert NEW_COLUMNS <= {c["name"] for c in inspect(engine).get_columns("pricing_plans")}

    command.downgrade(cfg, "0007_tenants")
    with engine.connect() as conn:
        restored = json.loads(conn.execute(text("SELECT tiers_json FROM pricing_plans")).scalar_one())
    assert restored == CENT_TIERS
    assert not NEW_COLUMNS & {c["name"] for c in inspect(engine).get_columns("pricing_plans")}
    command.upgrade(cfg, "head")
    engine.dispose()


def test_migration_0008_downgrade_refuses_sub_cent_tiers(tmp_path, monkeypatch):
    cfg, engine = _migration_db(tmp_path, monkeypatch)
    command.upgrade(cfg, "head")
    _insert_plan(engine, [{"up_to": None, "unit_amount_micros": 1500}])
    with pytest.raises(ValueError, match="10,000"):
        command.downgrade(cfg, "0007_tenants")
    with engine.connect() as conn:
        assert json.loads(conn.execute(text("SELECT tiers_json FROM pricing_plans")).scalar_one()) == [
            {"up_to": None, "unit_amount_micros": 1500}]
    assert NEW_COLUMNS <= {c["name"] for c in inspect(engine).get_columns("pricing_plans")}
    engine.dispose()


@pytest.mark.parametrize("bad", [12.5, "12", True, None])
def test_migration_0008_upgrade_refuses_non_integer_cents(tmp_path, monkeypatch, bad):
    cfg, engine = _migration_db(tmp_path, monkeypatch)
    command.upgrade(cfg, "0007_tenants")
    tiers = [{"up_to": 10000, "unit_amount_cents": 12}, {"up_to": None, "unit_amount_cents": bad}]
    _insert_plan(engine, tiers)
    with pytest.raises(ValueError, match="whole number of cents"):
        command.upgrade(cfg, "0008_units_micros")
    with engine.connect() as conn:  # nothing was rewritten or added: a fixed plan can simply be migrated again
        assert json.loads(conn.execute(text("SELECT tiers_json FROM pricing_plans")).scalar_one()) == tiers
    assert not NEW_COLUMNS & {c["name"] for c in inspect(engine).get_columns("pricing_plans")}
    engine.dispose()


def test_migration_0008_upgrade_accepts_integral_float_cents(tmp_path, monkeypatch):
    cfg, engine = _migration_db(tmp_path, monkeypatch)
    command.upgrade(cfg, "0007_tenants")
    _insert_plan(engine, [{"up_to": None, "unit_amount_cents": 9.0}])
    command.upgrade(cfg, "0008_units_micros")
    with engine.connect() as conn:
        assert json.loads(conn.execute(text("SELECT tiers_json FROM pricing_plans")).scalar_one()) == [
            {"up_to": None, "unit_amount_micros": 90_000}]
    engine.dispose()


def test_migration_0008_downgrade_refuses_a_non_minutes_tenants_plans(tmp_path, monkeypatch):
    # Tokens are priced per 1,000: written back as cents per minute they would bill 1,000x. Refuse instead.
    cfg, engine = _migration_db(tmp_path, monkeypatch)
    command.upgrade(cfg, "0008_units_micros")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tenants (id, name, source, usage_unit, created_at) VALUES "
                          "('aurva', 'Aurva Voice', 'seeded', 'tokens', '2026-12-10')"))
    _insert_plan(engine, [{"up_to": None, "unit_amount_micros": 20_000}])  # a whole number of cents
    with pytest.raises(ValueError, match="tokens"):
        command.downgrade(cfg, "0007_tenants")
    assert NEW_COLUMNS <= {c["name"] for c in inspect(engine).get_columns("pricing_plans")}
    with engine.begin() as conn:  # a minutes tenant downgrades as before
        conn.execute(text("UPDATE tenants SET usage_unit = 'minutes'"))
    command.downgrade(cfg, "0007_tenants")
    with engine.connect() as conn:
        assert json.loads(conn.execute(text("SELECT tiers_json FROM pricing_plans")).scalar_one()) == [
            {"up_to": None, "unit_amount_cents": 2}]
    engine.dispose()


def test_pricing_plan_new_columns_default(tenant, db):
    std = db.get(PricingPlan, ("aurva", "standard"))
    assert (std.collection_method, std.days_until_due, std.stripe_product_id, std.version, std.previous_prices) == (
        "charge_automatically", None, None, 1, None)


def test_unit_specs():
    assert UNITS == ("minutes", "tokens", "requests", "custom")
    assert unit_spec(None) == UnitSpec("minutes", 1, "minute", "minutes", "/min")
    assert unit_spec("minutes") == UnitSpec("minutes", 1, "minute", "minutes", "/min")
    assert unit_spec("tokens") == UnitSpec("tokens", 1000, "token", "tokens", "/1K tokens")
    assert unit_spec("requests") == UnitSpec("requests", 1, "request", "requests", "/request")
    assert unit_spec("custom", "page") == UnitSpec("custom", 1, "page", "pages", "/page")
    assert unit_spec("custom", "legal brief").plural == "legal briefs"
    assert unit_spec("custom") == UnitSpec("custom", 1, "unit", "units", "/unit")
    with pytest.raises(ValueError):
        unit_spec("bytes")


def test_billable_units():
    assert billable_units("minutes", 61) == 2
    assert billable_units("minutes", 9) == 0
    assert billable_units("tokens", 40_000) == 40_000
    assert billable_units("requests", 3) == 3
    assert billable_units("custom", 7) == 7
    with pytest.raises(ValueError):
        billable_units("tokens", -1)


def test_tenant_unit(db, tenant, selfserve):
    assert tenant_unit(db, "aurva") == unit_spec("minutes")
    assert tenant_unit(db, "acme-legal-x7k2") == unit_spec("tokens")
    assert tenant_unit(db, "no-such-tenant") == unit_spec("minutes")


def test_meter_event_name(db, tenant, selfserve):
    assert meter_event_name(db.get(Tenant, "aurva")) == "voice_minutes"
    assert meter_event_name(db.get(Tenant, "acme-legal-x7k2")) == "mp_usage_acme_legal_x7k2"
    assert meter_event_name(None) == "voice_minutes"


def test_catalog_sends_same_decimal_strings(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2")
    specs = {k["lookup_key"]: k["spec"] for n, k in fake_stripe.calls if n == "ensure_price"}
    std, prem = specs["mp_minutes_standard_v1"]["tiers"], specs["mp_minutes_premium_v1"]["tiers"]
    assert [t["unit_amount_decimal"] for t in std] == ["12", "10", "9"]
    assert [t["unit_amount_decimal"] for t in prem] == ["18", "16", "14"]
    assert [t["up_to"] for t in std] == [t["up_to"] for t in prem] == [10000, 50000, None]


def test_me_reports_unit_fields(api, selfserve):
    assert api.login("finance@acme.example").status_code == 200
    t = api.get("/api/v1/auth/me").json()["tenant"]
    assert (t["usage_unit"], t["per"], t["price_suffix"], t["singular"], t["plural"]) == (
        "tokens", 1000, "/1K tokens", "token", "tokens")


def test_me_reports_minutes_for_aurva(api, tenant):
    assert api.login("finance@aurva.example").status_code == 200
    t = api.get("/api/v1/auth/me").json()["tenant"]
    assert (t["usage_unit"], t["per"], t["price_suffix"], t["singular"], t["plural"]) == (
        "minutes", 1, "/min", "minute", "minutes")
