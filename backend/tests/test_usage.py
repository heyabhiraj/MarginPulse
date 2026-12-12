import hashlib
import json
from datetime import datetime, timezone

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.calls import ingest_calls
from app.chain import GENESIS, call_payload, canonical_json, verify_chain
from app.models import Call, MarginPolicy, PricingPlan, Tenant

EV = {"event_id": "ev_1", "customer": "acme_c1", "occurred_at": "2026-12-19T10:00:00Z", "quantity": 40000,
      "costs": {"llm": "0.0300", "embedding": "0.0012"}}
LEGACY_KEYS = {"call_id", "end_customer_id", "started_at", "duration_seconds", "billable_minutes", "cost_stt_micros",
               "cost_llm_micros", "cost_tts_micros", "cost_telephony_micros", "cost_total_micros", "payload_hash"}
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)


def post_usage(api, events, key="acme-test-key"):
    return api.post("/api/v1/usage", json={"events": events}, headers={"X-API-Key": key})


def test_token_event_accepted_with_costs_in_micros(api, selfserve, db):
    r = post_usage(api, [EV])
    assert r.json()["results"] == [{"event_id": "ev_1", "status": "accepted", "billable_units": 40000, "error": None}]
    row = db.scalar(select(Call).where(Call.call_id == "ev_1"))
    assert (row.unit, row.raw_quantity, row.billable_minutes, row.cost_total_micros) == ("tokens", 40000, 40000, 31200)
    assert row.billable_units == 40000
    assert row.costs_json == {"embedding": 1200, "llm": 30000}
    assert db.get(MarginPolicy, selfserve.tenant_id).first_call_at is not None


def test_minutes_unit_bills_ceil_seconds(api, selfserve, db):
    db.get(Tenant, selfserve.tenant_id).usage_unit = "minutes"
    db.commit()
    r = post_usage(api, [{**EV, "quantity": 61}])
    assert r.json()["results"][0]["billable_units"] == 2
    row = db.scalar(select(Call).where(Call.call_id == "ev_1"))
    assert (row.unit, row.raw_quantity, row.duration_seconds, row.billable_minutes) == ("minutes", 61, 61, 2)


def test_same_event_id_duplicate_or_rejected(api, selfserve):
    assert post_usage(api, [EV]).json()["results"][0]["status"] == "accepted"
    assert post_usage(api, [EV]).json()["results"][0]["status"] == "duplicate"
    res = post_usage(api, [{**EV, "quantity": 5}]).json()["results"][0]
    assert (res["status"], res["error"]) == ("rejected", "event_id already recorded with different data")


def test_rejections(api, selfserve):
    res = post_usage(api, [
        {**EV, "event_id": "a", "customer": "nobody"},
        {**EV, "event_id": "b", "occurred_at": "2026-12-21T10:00:00Z"},
        {**EV, "event_id": "c", "costs": {}},
    ]).json()["results"]
    assert [(r["status"], r["error"]) for r in res] == [
        ("rejected", "unknown customer 'nobody'"),
        ("rejected", "occurred_at is in the future"),
        ("rejected", "costs must include at least one component"),
    ]


def test_more_than_500_events_413(api, selfserve):
    r = post_usage(api, [{**EV, "event_id": f"e{i}"} for i in range(501)])
    assert r.status_code == 413
    assert r.json()["error"]["message"] == "At most 500 events per request"


def test_tenant_without_unit_409(api, selfserve, db):
    db.get(Tenant, selfserve.tenant_id).usage_unit = None
    db.commit()
    r = post_usage(api, [EV])
    assert r.status_code == 409
    assert r.json()["error"]["message"] == "Choose your unit and create a plan first."


def test_usage_rows_extend_calls_chain_and_verify(api, selfserve, db):
    post_usage(api, [EV, {**EV, "event_id": "ev_2"}])
    assert verify_chain(db, tenant_id=selfserve.tenant_id, chain="calls").ok
    row = db.scalar(select(Call).where(Call.call_id == "ev_1"))
    p = call_payload(row)
    assert "costs_json" in p and p["unit"] == "tokens" and p["raw_quantity"] == 40000


def test_voice_call_payload_unchanged(db, tenant):
    rec = {"call_id": "c1", "customer": "cc_bluefin", "started_at": "2026-12-11T10:00:00Z", "duration_seconds": 61,
           "costs": {"stt": "0.01", "llm": "0.02", "tts": "0.03", "telephony": "0.04"}}
    ingest_calls(db, tenant_id="aurva", records=[rec], now=NOW)
    db.commit()
    row = db.scalar(select(Call).where(Call.call_id == "c1"))
    assert row.unit == "minutes" and row.raw_quantity == 61 and row.costs_json is None
    payload = call_payload(row)
    assert set(payload) == LEGACY_KEYS
    assert row.row_hash == hashlib.sha256(f"{'0' * 64}|{canonical_json(payload)}".encode()).hexdigest()
    assert row.prev_hash == GENESIS


def _cfg(tmp_path, monkeypatch, name):
    url = f"sqlite:///{tmp_path/name}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    return cfg, create_engine(url)


INSERT_CALL = (
    "INSERT INTO calls (tenant_id, end_customer_id, call_id, started_at, duration_seconds, billable_minutes, "
    "cost_stt_micros, cost_llm_micros, cost_tts_micros, cost_telephony_micros, cost_total_micros, "
    "payload_hash, prev_hash, row_hash, created_at) VALUES ('aurva', 'c1', 'k1', '2026-12-11 10:00:00', 61, 2, "
    "1, 2, 3, 4, 10, 'h', :p, :r, '2026-12-11 10:00:00')")


def _seed_voice_call_at_0008(engine):
    started = datetime(2026, 12, 11, 10, tzinfo=timezone.utc)
    payload = {"call_id": "k1", "end_customer_id": "c1", "started_at": started.isoformat(), "duration_seconds": 61,
               "billable_minutes": 2, "cost_stt_micros": 1, "cost_llm_micros": 2, "cost_tts_micros": 3,
               "cost_telephony_micros": 4, "cost_total_micros": 10, "payload_hash": "h"}
    row_hash = hashlib.sha256(f"{GENESIS}|{canonical_json(payload)}".encode()).hexdigest()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO end_customers (id, tenant_id, external_ref, name, country, plan_key, "
                          "stripe_customer_id, stripe_subscription_id, period_start, period_end, created_at) VALUES ('c1', 'aurva', 'cc1', 'C', 'US', 'standard', "
                          "'cus_1', 'sub_1', '2026-12-01 00:00:00', '2027-01-01 00:00:00', '2026-12-01 00:00:00')"))
        conn.execute(text(INSERT_CALL), {"p": GENESIS, "r": row_hash})
        conn.execute(text("INSERT INTO chain_heads (tenant_id, chain, last_hash, length) VALUES ('aurva','calls',:h,1)"),
                     {"h": row_hash})


def test_migration_0009_backfills_and_old_chain_verifies(tmp_path, monkeypatch):
    cfg, engine = _cfg(tmp_path, monkeypatch, "usage.db")
    command.upgrade(cfg, "0008_units_micros")
    _seed_voice_call_at_0008(engine)
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        row = conn.execute(text("SELECT unit, raw_quantity, costs_json FROM calls")).one()
    assert (row.unit, row.raw_quantity, row.costs_json) == ("minutes", 61, None)
    with Session(engine) as s:
        assert verify_chain(s, tenant_id="aurva", chain="calls").ok
    command.downgrade(cfg, "0008_units_micros")
    with engine.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(calls)"))}
    assert not {"unit", "raw_quantity", "costs_json"} & cols
    command.upgrade(cfg, "head")
    engine.dispose()


def test_usage_is_tenant_scoped(api, tenant, selfserve):
    res = post_usage(api, [EV], key="aurva-test-key")
    r = res.json()["results"][0]
    assert (r["status"], r["error"]) == ("rejected", "unknown customer 'acme_c1'")


def test_cost_weighted_plan_bills_units_scaled_to_cost(api, growth, selfserve, db):
    plan = db.get(PricingPlan, (selfserve.tenant_id, "growth"))
    plan.billing_basis, plan.target_margin_bps = "cost_weighted", 6000
    db.commit()
    r = post_usage(api, [EV])
    # cost 31,200 micros at 60% margin needs 78,000 micros revenue = 39,000 tokens at 2,000 micros / 1,000
    assert r.json()["results"][0]["billable_units"] == 39000
    row = db.scalar(select(Call).where(Call.call_id == "ev_1"))
    assert (row.raw_quantity, row.billable_minutes, row.cost_total_micros) == (40000, 39000, 31200)


def test_flat_plan_unchanged_by_weighting_code(api, selfserve, db):
    assert post_usage(api, [EV]).json()["results"][0]["billable_units"] == 40000
