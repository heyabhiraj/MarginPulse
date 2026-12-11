from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.orm import sessionmaker

from app import stripe_gateway
from app.config import settings
from app.models import Call, EndCustomer, InvoiceVerification, MeterBatch
from app.verification import recheck_waiting
from app.worker import redrive_due, tenant_gateways, tick, tick_all
from tests.conftest import connect_key
from tests.factories import add_calls, ts
from tests.fakes import FakeStripeGateway

NOW = ts("2027-01-10") + 900
PERIOD = (ts("2026-12-10"), ts("2027-01-10"))


@pytest.fixture()
def db_factory(db_engine):
    return sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)


def _at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


def _verified_row(db, tenant, fake_stripe, *, diff, updated_at: int) -> None:
    """A verified invoice whose charge never completed: draft + held at Stripe, ledger matches (100 min × 12¢)."""
    ec = tenant.customers["bluefin"]
    add_calls(db, ec, minutes=100, cost_micros_per_min=60_000, calls=4, batch_status="sent")
    fake_stripe.add_draft_invoice("in_retry", "cus_bluefin", quantity=100, amount_cents=1_200,
                                  period_start=PERIOD[0], period_end=PERIOD[1])
    db.add(InvoiceVerification(
        stripe_invoice_id="in_retry", tenant_id=tenant.tenant_id, end_customer_id=ec.id,
        period_start=PERIOD[0], period_end=PERIOD[1], status="verified", diff_json=diff,
        first_seen_at=_at(NOW - 300), updated_at=_at(updated_at)))
    db.commit()


def _row(db) -> InvoiceVerification:
    db.expire_all()
    return db.get(InvoiceVerification, "in_retry")


def test_tick_pays_a_verified_invoice_whose_finalize_failed(db, db_factory, tenant, fake_stripe):
    """R-18: a verified row carrying last_error is re-driven by the worker and ends up paid."""
    _verified_row(db, tenant, fake_stripe, diff={"last_error": "Stripe timed out"}, updated_at=NOW - 5)
    result = tick(db_factory, fake_stripe, now=NOW)
    row = _row(db)
    assert result["redriven"] == 1
    assert row.status == "paid" and row.card_last4 == "4242"
    assert [n for n, _ in fake_stripe.calls].count("finalize_and_pay") == 1


def test_tick_redrives_a_verified_invoice_idle_past_two_minutes(db, db_factory, tenant, fake_stripe):
    """R-22: crash between the write-ahead commit and finalize (no last_error) → re-driven after 120 s."""
    _verified_row(db, tenant, fake_stripe, diff=None, updated_at=NOW - 121)
    assert tick(db_factory, fake_stripe, now=NOW)["redriven"] == 1
    assert _row(db).status == "paid"


def test_tick_leaves_a_recent_verified_invoice_alone(db, db_factory, tenant, fake_stripe):
    _verified_row(db, tenant, fake_stripe, diff=None, updated_at=NOW - 30)
    assert tick(db_factory, fake_stripe, now=NOW)["redriven"] == 0
    assert _row(db).status == "verified"
    assert "finalize_and_pay" not in [n for n, _ in fake_stripe.calls]


def test_tick_without_recheck_skips_verification(db, db_factory, tenant, fake_stripe):
    _verified_row(db, tenant, fake_stripe, diff={"last_error": "boom"}, updated_at=NOW - 5)
    result = tick(db_factory, fake_stripe, now=NOW, recheck=False)
    assert result["redriven"] == 0 and result["rechecked"] == 0
    assert _row(db).status == "verified"


def test_tick_meters_new_calls(db, db_factory, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    result = tick(db_factory, fake_stripe, now=NOW)
    assert result["metering"] == {"sent": 1, "failed": 0, "dead": 0}
    db.expire_all()
    assert db.query(MeterBatch).one().status == "sent"


def test_tick_without_gateway_only_runs_legacy_outbox(db, db_factory, tenant):
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    result = tick(db_factory, None, now=NOW)
    assert result["metering"] is None and result["legacy_sent"] == 0
    assert db.query(MeterBatch).count() == 0


# --- per-tenant worker (self-serve Task 9; Review Focus 1 and 5) ------------------------------------------------

ACME = "acme-legal-x7k2"
ACME_EVENT = "mp_usage_acme_legal_x7k2"


@pytest.fixture()
def no_skip_memory(monkeypatch):
    """Each test starts with an empty "already logged as skipped" memory."""
    import app.worker as worker
    monkeypatch.setattr(worker, "_skip_logged", set())


def _usage(db, tenant, selfserve) -> None:
    """30 minutes for Bluefin (Aurva) and 12,500 tokens for Acme's client."""
    add_calls(db, tenant.customers["bluefin"], minutes=30, cost_micros_per_min=60_000, calls=3)
    add_calls(db, selfserve.customer, minutes=12_500, cost_micros_per_min=10, calls=2)


def _customers_touched(fake: FakeStripeGateway) -> set[str]:
    return {k["stripe_customer_id"] for _, k in fake.calls if "stripe_customer_id" in k}


def test_tick_all_sends_each_tenants_batches_with_its_own_gateway(db, db_factory, tenant, selfserve, no_skip_memory):
    _usage(db, tenant, selfserve)
    P, A = FakeStripeGateway(), FakeStripeGateway()
    gws = {"aurva": P, ACME: A}
    result = tick_all(db_factory, now=NOW, resolve=lambda db, tid: gws.get(tid))
    assert {e["stripe_customer_id"] for e in P.meter_events} == {"cus_bluefin"}
    assert {e["event_name"] for e in P.meter_events} == {"voice_minutes"}
    assert {e["stripe_customer_id"] for e in A.meter_events} == {"cus_acme1"}
    assert {e["event_name"] for e in A.meter_events} == {ACME_EVENT}
    assert [e["value"] for e in A.meter_events] == [12_500] and [e["value"] for e in P.meter_events] == [30]
    assert _customers_touched(P) == {"cus_bluefin"} and _customers_touched(A) == {"cus_acme1"}
    assert result["tenants"]["aurva"]["metering"] == {"sent": 1, "failed": 0, "dead": 0}
    assert result["tenants"][ACME]["metering"] == {"sent": 1, "failed": 0, "dead": 0}
    db.expire_all()
    assert {(b.tenant_id, b.status) for b in db.query(MeterBatch)} == {("aurva", "sent"), (ACME, "sent")}


def test_tick_all_skips_selfserve_without_key(db, db_factory, tenant, selfserve, no_skip_memory, caplog):
    _usage(db, tenant, selfserve)
    P = FakeStripeGateway()
    with caplog.at_level("INFO", logger="app.worker"):
        result = tick_all(db_factory, now=NOW, resolve=lambda db, tid: {"aurva": P}.get(tid))
    db.expire_all()
    assert ACME not in result["tenants"]
    assert db.query(Call).filter(Call.tenant_id == ACME, Call.meter_batch_id.is_(None)).count() == 2
    assert db.query(MeterBatch).filter(MeterBatch.tenant_id == ACME).count() == 0
    assert {e["stripe_customer_id"] for e in P.meter_events} == {"cus_bluefin"}
    assert "cus_acme1" not in _customers_touched(P)
    assert ACME in caplog.text


def test_tick_all_real_resolution_never_falls_back_to_platform_key(db, db_factory, tenant, selfserve, monkeypatch,
                                                                  no_skip_memory):
    """The real `gateway_for_tenant`: Aurva gets the platform key, keyless Acme gets nothing (no platform fallback);
    once Acme connects, its next tick sends its usage on its own key."""
    built: dict[str, FakeStripeGateway] = {}
    monkeypatch.setattr(stripe_gateway, "build_gateway", lambda key: built.setdefault(key, FakeStripeGateway()))
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_platform")
    _usage(db, tenant, selfserve)
    tick_all(db_factory, now=NOW)
    assert set(built) == {"sk_test_platform"}
    assert {e["stripe_customer_id"] for e in built["sk_test_platform"].meter_events} == {"cus_bluefin"}
    assert db.query(Call).filter(Call.tenant_id == ACME, Call.meter_batch_id.is_(None)).count() == 2

    connect_key(db, ACME, "sk_test_acme")
    tick_all(db_factory, now=NOW + 5)
    assert [(e["stripe_customer_id"], e["event_name"], e["value"]) for e in built["sk_test_acme"].meter_events] == [
        ("cus_acme1", ACME_EVENT, 12_500)]
    assert "cus_acme1" not in _customers_touched(built["sk_test_platform"])


def test_tick_all_skips_a_tenant_whose_key_cannot_be_read(db, db_factory, tenant, selfserve, monkeypatch,
                                                          no_skip_memory, caplog):
    built: dict[str, FakeStripeGateway] = {}
    monkeypatch.setattr(stripe_gateway, "build_gateway", lambda key: built.setdefault(key, FakeStripeGateway()))
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_platform")
    connect_key(db, ACME, "sk_test_acme")
    monkeypatch.setattr(settings, "marginpulse_secret_key", Fernet.generate_key().decode())  # rotated: unreadable
    _usage(db, tenant, selfserve)
    with caplog.at_level("INFO"):
        result = tick_all(db_factory, now=NOW)
    assert set(built) == {"sk_test_platform"} and ACME not in result["tenants"]
    assert result["tenants"]["aurva"]["metering"]["sent"] == 1
    assert db.query(Call).filter(Call.tenant_id == ACME, Call.meter_batch_id.is_(None)).count() == 2
    assert ACME in caplog.text and "sk_test" not in caplog.text


def test_worker_resolves_an_unreadable_key_quietly(db, db_factory, tenant, selfserve, monkeypatch, no_skip_memory,
                                                   caplog):
    # The worker ticks every 2 s: an unreadable key must not log a WARNING per tick, only one skip line per process.
    monkeypatch.setattr(stripe_gateway, "build_gateway", lambda key: FakeStripeGateway())
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_platform")
    connect_key(db, ACME, "sk_test_acme")
    monkeypatch.setattr(settings, "marginpulse_secret_key", Fernet.generate_key().decode())  # rotated: unreadable
    with caplog.at_level("DEBUG"):
        for i in range(3):
            assert ACME not in tick_all(db_factory, now=NOW + 2 * i)["tenants"]
    about_acme = [r for r in caplog.records if ACME in r.getMessage()]
    assert len(about_acme) == 1 and about_acme[0].name == "app.worker"
    assert "SecretUnreadable" in about_acme[0].getMessage() and "sk_test" not in caplog.text


def test_request_path_still_logs_an_unreadable_key(db, selfserve, monkeypatch, caplog):
    from fastapi import HTTPException

    from app.gateways import RECONNECT, require_gateway

    connect_key(db, ACME, "sk_test_acme")
    monkeypatch.setattr(settings, "marginpulse_secret_key", Fernet.generate_key().decode())
    with caplog.at_level("WARNING", logger="app.gateways"), pytest.raises(HTTPException) as err:
        require_gateway(db, ACME)
    assert (err.value.status_code, err.value.detail) == (409, RECONNECT)
    assert ACME in caplog.text and "sk_test" not in caplog.text


def test_seeded_tenant_without_platform_key_warns_once(db, db_factory, tenant, monkeypatch, no_skip_memory, caplog):
    monkeypatch.setattr(settings, "stripe_secret_key", "")
    add_calls(db, tenant.customers["bluefin"], minutes=30, cost_micros_per_min=60_000, calls=3)
    with caplog.at_level("INFO", logger="app.worker"):
        for i in range(3):
            assert "aurva" not in tick_all(db_factory, now=NOW + 2 * i)["tenants"]
    about_aurva = [r for r in caplog.records if "aurva" in r.getMessage()]
    assert len(about_aurva) == 1 and about_aurva[0].levelname == "WARNING"
    assert "platform" in about_aurva[0].getMessage()


def test_selfserve_without_key_is_logged_at_info(db, tenant, selfserve, no_skip_memory, caplog):
    with caplog.at_level("INFO", logger="app.worker"):
        tenant_gateways(db, resolve=lambda db, tid: {"aurva": FakeStripeGateway()}.get(tid))
    [record] = [r for r in caplog.records if ACME in r.getMessage()]
    assert record.levelname == "INFO"


def test_skipped_tenant_is_logged_once_per_process(db, tenant, selfserve, no_skip_memory, caplog):
    P = FakeStripeGateway()
    with caplog.at_level("INFO", logger="app.worker"):
        for _ in range(3):
            assert [t for t, _, _ in tenant_gateways(db, resolve=lambda db, tid: {"aurva": P}.get(tid))] == ["aurva"]
    assert sum(ACME in r.getMessage() for r in caplog.records) == 1
    A = FakeStripeGateway()
    with caplog.at_level("INFO", logger="app.worker"):
        tenant_gateways(db, resolve=lambda db, tid: {"aurva": P, ACME: A}.get(tid))  # usable again
        tenant_gateways(db, resolve=lambda db, tid: {"aurva": P}.get(tid))  # and lost again: logged again
    assert sum(ACME in r.getMessage() for r in caplog.records) == 2


def test_tick_all_meters_a_tenant_id_without_a_tenant_row_on_the_platform_key(db, db_factory, monkeypatch,
                                                                              no_skip_memory):
    """Usage of an id with no tenant row (pre-tenants data) is still metered, as before: platform key, voice meter."""
    built: dict[str, FakeStripeGateway] = {}
    monkeypatch.setattr(stripe_gateway, "build_gateway", lambda key: built.setdefault(key, FakeStripeGateway()))
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_platform")
    ec = EndCustomer(tenant_id="legacy-co", external_ref="cc_old", name="Old Co", country="US", plan_key="standard",
                     stripe_customer_id="cus_old", stripe_subscription_id="sub_old",
                     period_start=PERIOD[0], period_end=PERIOD[1])
    db.add(ec)
    db.commit()
    add_calls(db, ec, minutes=9, cost_micros_per_min=60_000, calls=3)
    result = tick_all(db_factory, now=NOW)
    assert result["tenants"]["legacy-co"]["metering"]["sent"] == 1
    assert [(e["stripe_customer_id"], e["event_name"], e["value"]) for e in built["sk_test_platform"].meter_events] == [
        ("cus_old", "voice_minutes", 9)]


def test_tenant_gateways_lists_tenant_gateway_and_meter_event_name(db, tenant, selfserve, no_skip_memory):
    P, A = FakeStripeGateway(), FakeStripeGateway()
    gws = {"aurva": P, ACME: A}
    assert tenant_gateways(db, resolve=lambda db, tid: gws.get(tid)) == [
        (ACME, A, ACME_EVENT), ("aurva", P, "voice_minutes")]


def test_tenant_gateways_isolates_a_resolve_error(db, tenant, selfserve, no_skip_memory, caplog):
    P = FakeStripeGateway()

    def resolve(db, tid):
        if tid == ACME:
            raise RuntimeError("sk_test_SECRET boom")
        return P
    with caplog.at_level("INFO", logger="app.worker"):
        assert tenant_gateways(db, resolve=resolve) == [("aurva", P, "voice_minutes")]
    assert ACME in caplog.text and "RuntimeError" in caplog.text and "SECRET" not in caplog.text


def test_one_tenant_failure_does_not_stop_others(db, db_factory, tenant, selfserve, no_skip_memory):
    _usage(db, tenant, selfserve)
    P, A = FakeStripeGateway(), FakeStripeGateway()
    A.fail_next["send_meter_event"] = RuntimeError("Stripe is down for Acme")
    result = tick_all(db_factory, now=NOW, resolve=lambda db, tid: {"aurva": P, ACME: A}.get(tid))
    db.expire_all()
    batches = {b.tenant_id: b for b in db.query(MeterBatch)}
    assert batches["aurva"].status == "sent"
    assert batches[ACME].status == "pending" and batches[ACME].attempts == 1
    assert result["tenants"][ACME]["metering"] == {"sent": 0, "failed": 1, "dead": 0}


def test_a_tenant_step_that_raises_does_not_stop_others(db, db_factory, tenant, selfserve, monkeypatch,
                                                        no_skip_memory):
    """Acme (first by id) blows up inside its metering step: Aurva is still metered in the same tick."""
    import app.worker as worker
    real = worker.run_metering_tick

    def boom_for_acme(db, gateway, *, now, tenant_id=None, event_name=None):
        if tenant_id == ACME:
            raise RuntimeError("database hiccup")
        return real(db, gateway, now=now, tenant_id=tenant_id, event_name=event_name)
    monkeypatch.setattr(worker, "run_metering_tick", boom_for_acme)
    _usage(db, tenant, selfserve)
    P, A = FakeStripeGateway(), FakeStripeGateway()
    result = tick_all(db_factory, now=NOW, resolve=lambda db, tid: {"aurva": P, ACME: A}.get(tid))
    assert result["tenants"][ACME]["metering"] is None
    assert result["tenants"]["aurva"]["metering"]["sent"] == 1
    assert A.meter_events == []


def _waiting_row(db, ec, invoice_id: str, *, status: str = "waiting", diff=None, updated_at: int = NOW) -> None:
    db.add(InvoiceVerification(
        stripe_invoice_id=invoice_id, tenant_id=ec.tenant_id, end_customer_id=ec.id,
        period_start=PERIOD[0], period_end=PERIOD[1], status=status, diff_json=diff,
        first_seen_at=_at(NOW - 300), updated_at=_at(updated_at)))
    db.commit()


def _invoice_ids_fetched(fake: FakeStripeGateway) -> list[str]:
    return [k["invoice_id"] for n, k in fake.calls if "invoice_id" in k]


def test_recheck_waiting_is_tenant_scoped(db, tenant, selfserve):
    fake = FakeStripeGateway()
    for ec, invoice_id in ((tenant.customers["bluefin"], "in_aurva"), (selfserve.customer, "in_acme")):
        fake.add_draft_invoice(invoice_id, ec.stripe_customer_id, quantity=0, amount_cents=0,
                               period_start=PERIOD[0], period_end=PERIOD[1])
        _waiting_row(db, ec, invoice_id)
    assert recheck_waiting(db, fake, now=NOW, tenant_id=ACME) == 1
    assert _invoice_ids_fetched(fake) == ["in_acme"]


def test_redrive_due_is_tenant_scoped(db, tenant, selfserve):
    _waiting_row(db, tenant.customers["bluefin"], "in_aurva", status="verified", diff={"last_error": "boom"})
    _waiting_row(db, selfserve.customer, "in_acme", status="verified", diff={"last_error": "boom"})
    assert sorted(redrive_due(db, now=NOW)) == ["in_acme", "in_aurva"]
    assert redrive_due(db, now=NOW, tenant_id=ACME) == ["in_acme"]
    assert redrive_due(db, now=NOW, tenant_id="aurva") == ["in_aurva"]


def test_tick_all_rechecks_and_redrives_each_tenant_with_its_own_gateway(db, db_factory, tenant, selfserve,
                                                                         no_skip_memory):
    P, A = FakeStripeGateway(), FakeStripeGateway()
    _verified_row(db, tenant, P, diff={"last_error": "Stripe timed out"}, updated_at=NOW - 5)  # Aurva: re-drive
    A.add_draft_invoice("in_acme", "cus_acme1", quantity=0, amount_cents=0,
                        period_start=PERIOD[0], period_end=PERIOD[1])
    _waiting_row(db, selfserve.customer, "in_acme")  # Acme: waiting → recheck
    result = tick_all(db_factory, now=NOW, resolve=lambda db, tid: {"aurva": P, ACME: A}.get(tid))
    assert set(_invoice_ids_fetched(P)) == {"in_retry"} and set(_invoice_ids_fetched(A)) == {"in_acme"}
    assert result["tenants"]["aurva"]["redriven"] == 1 and result["tenants"][ACME]["rechecked"] == 1
    assert _row(db).status == "paid"


def test_tick_all_without_recheck_only_meters(db, db_factory, tenant, selfserve, no_skip_memory):
    P, A = FakeStripeGateway(), FakeStripeGateway()
    _verified_row(db, tenant, P, diff={"last_error": "boom"}, updated_at=NOW - 5)
    _waiting_row(db, selfserve.customer, "in_acme")
    result = tick_all(db_factory, now=NOW, recheck=False, resolve=lambda db, tid: {"aurva": P, ACME: A}.get(tid))
    assert _invoice_ids_fetched(P) == [] and _invoice_ids_fetched(A) == []
    assert result["tenants"]["aurva"]["rechecked"] == 0 and result["tenants"]["aurva"]["redriven"] == 0


def test_tick_all_runs_the_legacy_outbox_once(db_factory, tenant, selfserve, monkeypatch, no_skip_memory):
    import app.worker as worker
    runs = []
    monkeypatch.setattr(worker.billing, "flush_meter_outbox", lambda db: runs.append(1) or 0)
    P = FakeStripeGateway()
    result = tick_all(db_factory, now=NOW, resolve=lambda db, tid: P)
    assert runs == [1] and result["legacy_sent"] == 0
