from sqlalchemy import inspect
from alembic import command
from alembic.config import Config

NEW_TABLES = {"end_customers", "calls", "meter_batches", "pricing_plans", "margin_policies",
              "deal_requests", "invoice_verifications", "audit_events", "chain_heads"}


def test_migration_0006_creates_tables(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path/'m.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    command.upgrade(cfg, "head")
    from sqlalchemy import create_engine
    insp = inspect(create_engine(url))
    assert NEW_TABLES <= set(insp.get_table_names())
    assert "role" in {c["name"] for c in insp.get_columns("dashboard_users")}
    idx = {i["name"]: i for i in insp.get_indexes("dashboard_users")}
    assert not idx["ix_dashboard_users_customer_id"]["unique"]


def test_migration_0006_downgrade_roundtrip(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path/'m.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0005_shared_rate_limits")
    from sqlalchemy import create_engine
    insp = inspect(create_engine(url))
    assert not (NEW_TABLES & set(insp.get_table_names()))
    assert "role" not in {c["name"] for c in insp.get_columns("dashboard_users")}
    command.upgrade(cfg, "head")


def test_tenant_fixture_seeds_demo_world(tenant, db):
    from app.models import EndCustomer, PricingPlan
    assert {c.external_ref for c in db.query(EndCustomer)} == {"cc_bluefin", "cc_lantern", "cc_northwind"}
    assert db.get(PricingPlan, ("aurva", "standard")).platform_fee_cents == 50_000
    expected = {
        "cc_bluefin": ("Bluefin Health", "US"),
        "cc_lantern": ("Lantern Retail", "US"),
        "cc_northwind": ("Northwind Insurance", "GB"),
    }
    for c in db.query(EndCustomer):
        assert (c.name, c.country) == expected[c.external_ref]
        assert c.plan_key == "standard"
    std = db.get(PricingPlan, ("aurva", "standard"))
    prem = db.get(PricingPlan, ("aurva", "premium"))
    assert std.tiers_json == [{"up_to": 10_000, "unit_amount_micros": 120_000},
                              {"up_to": 50_000, "unit_amount_micros": 100_000},
                              {"up_to": None, "unit_amount_micros": 90_000}]
    assert prem.tiers_json == [{"up_to": 10_000, "unit_amount_micros": 180_000},
                               {"up_to": 50_000, "unit_amount_micros": 160_000},
                               {"up_to": None, "unit_amount_micros": 140_000}]
    assert std.platform_fee_cents == prem.platform_fee_cents == 50_000
    assert (std.stripe_metered_price_id, prem.stripe_metered_price_id) == ("price_std", "price_prem")
    assert std.stripe_platform_price_id == prem.stripe_platform_price_id == "price_platform"


def test_api_fixture_shares_db_and_logs_in(tenant, api):
    r = api.login("finance@aurva.example")
    assert r.status_code == 200


def test_add_calls_and_fake_gateway(tenant, db, fake_stripe):
    from tests.factories import add_calls
    ec = tenant.customers["bluefin"]
    rows = add_calls(db, ec, minutes=95, cost_micros_per_min=60_000, calls=10, batch_status="pending")
    assert sum(c.billable_minutes for c in rows) == 95
    assert sum(c.cost_total_micros for c in rows) == 95 * 60_000
    assert len({c.meter_batch_id for c in rows}) == 1
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id="cus_bluefin",
                                 value=7, identifier="x", timestamp=1)
    assert fake_stripe.meter_event_total(meter_id="m", stripe_customer_id="cus_bluefin", start=0, end=9) == 7


def test_migrations_keep_existing_loggers_enabled(tmp_path, monkeypatch):
    """The API auto-migrates at startup; alembic's fileConfig must not silence uvicorn's or the app's loggers
    (it did: webhook 500s and their tracebacks never reached the API log)."""
    import logging
    url = f"sqlite:///{tmp_path/'log.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    loggers = [logging.getLogger(name) for name in ("uvicorn.error", "uvicorn.access", "app.main", "app.worker")]
    for lg in loggers:
        monkeypatch.setattr(lg, "disabled", False)
    command.upgrade(cfg, "head")
    assert [lg.name for lg in loggers if lg.disabled] == []
