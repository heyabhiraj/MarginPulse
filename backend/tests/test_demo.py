from datetime import datetime, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app import demo
from app.demo import DEMO_PROFILES, DemoProgress, Profile, generate_calls, simulate_month
from app.models import Call, EndCustomer, MeterBatch

START = datetime(2026, 12, 10, tzinfo=timezone.utc)


def test_generated_minutes_hit_target_exactly_and_costs_match():
    from app.money import billable_minutes, parse_usd_to_micros
    calls = generate_calls(DEMO_PROFILES["cc_bluefin"], seed=42, start=START)
    minutes = sum(billable_minutes(c["duration_seconds"]) for c in calls)
    llm = sum(parse_usd_to_micros(c["costs"]["llm"]) for c in calls)
    assert minutes == 40_120 and llm == 40_120 * 55_000


def test_generation_is_deterministic():
    a = generate_calls(DEMO_PROFILES["cc_lantern"], seed=42, start=START)
    assert a == generate_calls(DEMO_PROFILES["cc_lantern"], seed=42, start=START)


def test_generated_calls_inside_window_and_ids_stable():
    calls = generate_calls(DEMO_PROFILES["cc_northwind"], seed=7, start=START)
    assert calls[0]["call_id"] == "cc_northwind-7-000000"
    for c in calls:
        ts = datetime.fromisoformat(c["started_at"])
        assert 0 <= (ts - START).total_seconds() < 600


def test_demo_routes_hidden_unless_enabled(api, tenant, monkeypatch):
    monkeypatch.setattr("app.config.settings.demo_console", False)
    api.login("finance@aurva.example")
    r = api.post("/api/v1/demo/advance-clock")
    assert r.status_code == 404


def test_demo_routes_hidden_in_production(api, tenant, monkeypatch):
    monkeypatch.setattr("app.config.settings.demo_console", True)
    monkeypatch.setattr("app.config.settings.app_env", "production")
    api.login("finance@aurva.example")
    assert api.get("/api/v1/demo/progress").status_code == 404


def test_demo_requires_finance_admin(api, tenant, monkeypatch):
    monkeypatch.setattr("app.config.settings.demo_console", True)
    assert api.get("/api/v1/demo/progress").status_code == 401
    api.login("sales@aurva.example")
    assert api.get("/api/v1/demo/progress").status_code == 403


def test_inject_duplicate_bypasses_ledger(api, tenant, fake_stripe, monkeypatch, db):
    monkeypatch.setattr("app.config.settings.demo_console", True)
    api.login("finance@aurva.example")
    api.post("/api/v1/demo/inject-duplicate", json={"end_customer_id": tenant.customers["bluefin"].id, "minutes": 20})
    sent = [k for n, k in fake_stripe.calls if n == "send_meter_event"][0]
    assert sent["value"] == 20 and sent["identifier"].startswith("mp-inject-")
    from app.models import AuditEvent
    assert db.query(Call).count() == 0 and db.query(MeterBatch).count() == 0
    assert db.query(AuditEvent).filter_by(action="demo.injected_duplicate").count() == 1


def _call(db, ec, minutes, batch=None):
    db.add(Call(tenant_id="aurva", end_customer_id=ec.id, call_id=f"c{db.query(Call).count()}", started_at=START,
                duration_seconds=minutes * 60, billable_minutes=minutes, payload_hash="h", prev_hash="", row_hash="",
                meter_batch_id=batch.id if batch else None))
    db.flush()


def _sent_batch(db, ec, value):
    b = MeterBatch(tenant_id="aurva", end_customer_id=ec.id, stripe_customer_id=ec.stripe_customer_id,
                   value=value, identifier=f"b{value}{ec.id}", meter_timestamp=1, status="sent")
    db.add(b)
    db.flush()
    return b


def test_stripe_sync_ok_pending_and_mismatch(db, tenant, fake_stripe):
    bf = tenant.customers["bluefin"]
    b = _sent_batch(db, bf, 30)
    _call(db, bf, 30, b)
    db.commit()
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id=bf.stripe_customer_id,
                                 value=30, identifier="x1", timestamp=1_797_000_000)
    rows = {r["external_ref"]: r for r in demo.stripe_sync(db, fake_stripe, tenant_id="aurva", now=1_800_000_000)}
    assert rows["cc_bluefin"] == {"external_ref": "cc_bluefin", "name": "Bluefin Health", "ledger_minutes": 30,
                                  "stripe_minutes": 30, "pending_minutes": 0, "injected_minutes": 0,
                                  "ok": True, "cancellable": [], "cancel_allowed": False,
                                  "end_customer_id": bf.id, "reason": None}
    # pending minutes make it not ok
    _call(db, bf, 5)
    db.commit()
    row = [r for r in demo.stripe_sync(db, fake_stripe, tenant_id="aurva", now=1_800_000_000)
           if r["external_ref"] == "cc_bluefin"][0]
    assert row["pending_minutes"] == 5 and row["ok"] is False
    # duplicate injected into Stripe: stripe > ledger
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=bf.id, minutes=20)
    row = [r for r in demo.stripe_sync(db, fake_stripe, tenant_id="aurva", now=1_800_000_000)
           if r["external_ref"] == "cc_bluefin"][0]
    assert row["stripe_minutes"] == 50 and row["ledger_minutes"] == 30 and row["ok"] is False
    end = [k for n, k in fake_stripe.calls if n == "meter_event_total"][-1]["end"]
    assert end == 1_800_000_300


def test_advance_clock_targets_max_period_end_plus_600(db, tenant, fake_stripe, api, monkeypatch):
    with pytest.raises(Exception) as exc:
        demo.advance_clock(db, fake_stripe, tenant_id="aurva", now=1)
    assert exc.value.status_code == 409
    tenant.customers["bluefin"].stripe_clock_id = "clock_1"
    tenant.customers["lantern"].stripe_clock_id = "clock_1"
    tenant.customers["lantern"].period_end += 1000
    db.commit()
    target = demo.advance_clock(db, fake_stripe, tenant_id="aurva", now=1)
    assert target == tenant.customers["lantern"].period_end + 600
    advances = [k for n, k in fake_stripe.calls if n == "advance_clock"]
    assert advances == [{"clock_id": "clock_1", "to": target}]


def test_advance_clock_route_409_without_clock(api, tenant, monkeypatch):
    monkeypatch.setattr("app.config.settings.demo_console", True)
    api.login("finance@aurva.example")
    assert api.post("/api/v1/demo/advance-clock").status_code == 409


def test_simulate_409_while_running(api, tenant, monkeypatch):
    from app.routers import demo as demo_router
    monkeypatch.setattr("app.config.settings.demo_console", True)
    monkeypatch.setattr(demo_router, "PROGRESS", DemoProgress(running=True, calls_done=3, calls_total=9))
    api.login("finance@aurva.example")
    assert api.post("/api/v1/demo/simulate").status_code == 409
    body = api.get("/api/v1/demo/progress").json()
    assert body == {"running": True, "calls_done": 3, "calls_total": 9, "error": None}


def test_simulate_month_end_to_end_and_idempotent(db_engine, db, tenant):
    tiny = {
        "cc_bluefin": Profile("cc_bluefin", 120, 11, {"stt": 10_000, "llm": 55_000, "tts": 45_000, "telephony": 15_000}),
        "cc_lantern": Profile("cc_lantern", 90, 3, {"stt": 7_000, "llm": 12_000, "tts": 15_000, "telephony": 11_000}),
        "cc_northwind": Profile("cc_northwind", 50, 5, {"stt": 8_000, "llm": 20_000, "tts": 15_000, "telephony": 12_000}),
    }
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    for ec in db.query(EndCustomer):
        ec.period_start = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
    db.commit()
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    progress = DemoProgress()
    assert progress.try_start() and not progress.try_start()
    simulate_month(factory, tenant_id="aurva", duration_seconds=0, progress=progress, profiles=tiny,
                   now_fn=lambda: now)
    assert progress.snapshot()["running"] is False and progress.error is None
    expected = sum(len(generate_calls(p, seed=42, start=now)) for p in tiny.values())
    assert progress.calls_done == progress.calls_total == expected
    db.expire_all()
    assert db.query(Call).count() == expected
    assert sum(c.billable_minutes for c in db.query(Call)) == 260
    # re-run: all duplicates, nothing new
    progress2 = DemoProgress()
    progress2.try_start()
    simulate_month(factory, tenant_id="aurva", duration_seconds=0, progress=progress2, profiles=tiny,
                   now_fn=lambda: now)
    db.expire_all()
    assert progress2.error is None and db.query(Call).count() == expected


def _setup_sim(db, db_engine, period_start):
    for ec in db.query(EndCustomer):
        ec.period_start = period_start
    db.commit()
    return sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)


TINY = {
    "cc_bluefin": Profile("cc_bluefin", 120, 11, {"stt": 10_000, "llm": 55_000, "tts": 45_000, "telephony": 15_000}),
    "cc_lantern": Profile("cc_lantern", 90, 3, {"stt": 7_000, "llm": 12_000, "tts": 15_000, "telephony": 11_000}),
    "cc_northwind": Profile("cc_northwind", 50, 5, {"stt": 8_000, "llm": 20_000, "tts": 15_000, "telephony": 12_000}),
}


def _run(factory, now, progress=None):
    progress = progress or DemoProgress()
    progress.try_start()
    simulate_month(factory, tenant_id="aurva", duration_seconds=0, progress=progress, profiles=TINY,
                   now_fn=lambda: now)
    return progress


def test_calls_never_future_dated_when_period_just_started(db_engine, db, tenant):
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    ps = int(now.timestamp()) - 60
    factory = _setup_sim(db, db_engine, ps)
    p = _run(factory, now)
    assert p.error is None
    db.expire_all()
    calls = db.query(Call).all()
    assert calls
    for c in calls:
        started = c.started_at if c.started_at.tzinfo else c.started_at.replace(tzinfo=timezone.utc)
        assert ps <= started.timestamp() <= now.timestamp()


def test_customer_skipped_when_period_not_started(db_engine, db, tenant):
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    factory = _setup_sim(db, db_engine, int(now.timestamp()) + 3600)
    p = _run(factory, now)
    assert "hasn't started yet" in p.error and p.running is False
    db.expire_all()
    assert db.query(Call).count() == 0


def test_thread_failure_sets_error_and_resets_running():
    def boom():
        raise RuntimeError("db down")
    progress = DemoProgress()
    progress.try_start()
    simulate_month(boom, tenant_id="aurva", duration_seconds=0, progress=progress)
    assert progress.running is False and "db down" in progress.error


def test_rerun_after_ten_minutes_is_all_duplicates(db_engine, db, tenant):
    ps = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
    factory = _setup_sim(db, db_engine, ps)
    first = _run(factory, datetime.fromtimestamp(ps + 700, timezone.utc))
    db.expire_all()
    n = db.query(Call).count()
    assert first.error is None and n > 0
    second = _run(factory, datetime.fromtimestamp(ps + 5000, timezone.utc))
    db.expire_all()
    assert second.error is None and db.query(Call).count() == n


def test_inject_duplicate_uses_the_test_clock_time(db, tenant, fake_stripe):
    """Stripe rejects a test-clock customer's meter event stamped later than the clock + 300 s."""
    tenant.customers["bluefin"].stripe_clock_id = "clock_demo"
    db.commit()
    fake_stripe.now = 5_000
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=tenant.customers["bluefin"].id, now=90_000)
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=tenant.customers["lantern"].id, now=90_000)
    sent = {k["stripe_customer_id"]: k["timestamp"] for n, k in fake_stripe.calls if n == "send_meter_event"}
    assert sent == {"cus_bluefin": 5_000, "cus_lantern": 90_000}


def _bluefin_row(db, fake_stripe):
    return [r for r in demo.stripe_sync(db, fake_stripe, tenant_id="aurva", now=1_800_000_000)
            if r["external_ref"] == "cc_bluefin"][0]


def _ledger_30(db, tenant):
    bf = tenant.customers["bluefin"]
    _call(db, bf, 30, _sent_batch(db, bf, 30))
    db.commit()
    return bf


def test_stripe_sync_counts_injected_minutes_as_expected(db, tenant, fake_stripe):
    bf = _ledger_30(db, tenant)
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id=bf.stripe_customer_id,
                                 value=30, identifier="x1", timestamp=1_797_000_000)
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=bf.id, minutes=20, now=1_797_000_000)
    row = _bluefin_row(db, fake_stripe)
    assert row["stripe_minutes"] == 50 and row["ledger_minutes"] == 30
    assert row["injected_minutes"] == 20 and row["ok"] is True


def test_stripe_sync_flags_unexplained_extra_minutes(db, tenant, fake_stripe):
    bf = _ledger_30(db, tenant)
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id=bf.stripe_customer_id,
                                 value=37, identifier="x1", timestamp=1_797_000_000)
    row = _bluefin_row(db, fake_stripe)
    assert row["injected_minutes"] == 0 and row["ok"] is False


def test_injection_outside_window_is_ignored(db, tenant, fake_stripe):
    bf = _ledger_30(db, tenant)
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id=bf.stripe_customer_id,
                                 value=30, identifier="x1", timestamp=1_797_000_000)
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=bf.id, minutes=20, now=1_000)  # before period
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=bf.id, minutes=5, now=1_900_000_000)  # future
    # an older audit row with no timestamp is ignored too
    demo.record_audit(db, tenant_id="aurva", actor="x", actor_kind="user", action="demo.injected_duplicate",
                      subject_type="end_customer", subject_id=bf.id, details={"minutes": 9, "identifier": "old"})
    db.commit()
    row = _bluefin_row(db, fake_stripe)
    assert row["stripe_minutes"] == 30 and row["injected_minutes"] == 0 and row["ok"] is True


def test_injection_window_is_minute_aligned_like_stripe(db, tenant, fake_stripe):
    bf = _ledger_30(db, tenant)
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id=bf.stripe_customer_id,
                                 value=30, identifier="x1", timestamp=1_797_000_000)
    now = 1_800_000_010  # now + 300 = ...310 -> ceiled to ...340
    edge = 1_800_000_320  # past now + 300 but inside the ceiled minute
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=bf.id, minutes=20, now=edge)
    row = [r for r in demo.stripe_sync(db, fake_stripe, tenant_id="aurva", now=now) if r["external_ref"] == "cc_bluefin"][0]
    assert row["stripe_minutes"] == 50 and row["injected_minutes"] == 20 and row["ok"] is True


def test_malformed_injection_audit_row_is_skipped(db, tenant, fake_stripe):
    bf = _ledger_30(db, tenant)
    fake_stripe.send_meter_event(event_name="voice_minutes", stripe_customer_id=bf.stripe_customer_id,
                                 value=30, identifier="x1", timestamp=1_797_000_000)
    ev = demo.record_audit(db, tenant_id="aurva", actor="x", actor_kind="user", action="demo.injected_duplicate",
                           subject_type="end_customer", subject_id=bf.id, details={})
    ev.details_json = "{not json"
    db.commit()
    row = _bluefin_row(db, fake_stripe)
    assert row["injected_minutes"] == 0 and row["ok"] is True


def test_demo_stripe_sync_rows_offer_cancel(api, tenant, fake_stripe, db):
    ident = demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=tenant.customers["bluefin"].id,
                                  minutes=20, now=fake_stripe.now)
    rows = {r["external_ref"]: r for r in demo.stripe_sync(db, fake_stripe, tenant_id="aurva", now=fake_stripe.now + 3600)}
    assert rows["cc_bluefin"]["cancellable"] == [{"identifier": ident, "units": 20}]
    assert rows["cc_bluefin"]["cancel_allowed"] is True
    assert rows["cc_lantern"]["cancellable"] == [] and rows["cc_lantern"]["cancel_allowed"] is False
    assert rows["cc_bluefin"]["end_customer_id"] == tenant.customers["bluefin"].id
    assert rows["cc_bluefin"]["reason"] is None


def test_demo_stripe_sync_rows_say_why_cancel_is_unavailable(db, tenant, fake_stripe):
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=tenant.customers["bluefin"].id,
                          minutes=20, now=fake_stripe.now)
    fake_stripe.now = 1_900_000_000  # past the period end
    row = _bluefin_row(db, fake_stripe)
    assert row["cancel_allowed"] is False
    assert row["reason"] == "The period has closed. Use an invoice correction instead."


def test_inject_duplicate_uses_the_tenants_meter_event_name(db, tenant, growth, fake_stripe):
    """A self-serve tenant's meter is mp_usage_<tenant id>; Aurva keeps voice_minutes."""
    demo.inject_duplicate(db, fake_stripe, tenant_id=growth.tenant_id, end_customer_id=growth.customer.id, now=90_000)
    demo.inject_duplicate(db, fake_stripe, tenant_id="aurva", end_customer_id=tenant.customers["bluefin"].id, now=90_000)
    sent = {k["stripe_customer_id"]: k["event_name"] for n, k in fake_stripe.calls if n == "send_meter_event"}
    assert sent == {"cus_acme1": "mp_usage_acme_legal_x7k2", "cus_bluefin": "voice_minutes"}
