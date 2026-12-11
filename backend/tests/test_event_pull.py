"""Event pull for self-serve tenants (self-serve spec §3, Review Focus 2): Stripe events are pulled per tenant with
that tenant's own gateway, processed oldest first, and the cursor moves only past events that were processed."""

import json
import logging

import pytest
import stripe
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app import event_pull, stripe_gateway, webhooks
from app.config import settings
from app.event_pull import LOOKBACK_SECONDS, PullReport, format_cursor, parse_cursor, pull_tenant_events
from app.models import (AuditEvent, BillingEvent, EndCustomer, InvoiceVerification, StripeCustomer, Tenant,
                        TenantBilling)
from app.stripe_gateway import PULLED_EVENT_TYPES
from app.webhooks import event_tenant, handle_event, process_event
from app.worker import tick_all
from tests.conftest import connect_key
from tests.factories import ts
from tests.fakes import FakeStripeGateway, kwargs_of

TID = "acme-legal-x7k2"
BETA = "beta-labs-q1w2"
NOW = ts("2027-01-10") + 900


@pytest.fixture()
def db_factory(db_engine):
    return sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)


@pytest.fixture(autouse=True)
def fresh_failure_counters(monkeypatch):
    """The worker keeps failure counters in memory; every test starts with none."""
    monkeypatch.setattr(event_pull, "_failures", {})


class Handled(list):
    """Event ids the handler was given, in order; `scopes` holds the tenant scope of each call."""

    def __init__(self):
        super().__init__()
        self.scopes: list[str | None] = []


@pytest.fixture()
def handled(monkeypatch):
    """Replace the event handler with one that records the event ids it was given (and the tenant scope)."""
    seen = Handled()

    def record(db, gateway, event, *, now, tenant_id=None):
        seen.append(event["id"])
        seen.scopes.append(tenant_id)
        return "ignored"

    monkeypatch.setattr(webhooks, "handle_event", record)
    return seen


def _cursor(db, tenant_id: str = TID, value: str | None = "99:") -> None:
    db.get(Tenant, tenant_id).event_cursor = value
    db.commit()


def _tenant(db, tenant_id: str = TID) -> Tenant:
    db.expire_all()
    return db.get(Tenant, tenant_id)


def _recorded(db) -> set[str]:
    db.expire_all()
    return set(db.scalars(select(BillingEvent.stripe_event_id)))


def _invoice_event(fake, event_id, created, customer="cus_acme1", invoice_id=None, etype="invoice.created"):
    return fake.add_event(event_id, etype, created, {"id": invoice_id or f"in_{event_id}", "customer": customer})


def _three_acme_events(fake) -> None:
    for i, created in ((1, 100), (2, 101), (3, 102)):
        _invoice_event(fake, f"evt_{i}", created)


# --- the brief's tests --------------------------------------------------------------------------------------

def test_pull_processes_oldest_first_and_moves_cursor(db, selfserve, fake_stripe, handled):
    _cursor(db)
    _invoice_event(fake_stripe, "evt_3", 102)  # inserted out of order: the gateway returns them oldest first
    _invoice_event(fake_stripe, "evt_1", 100)
    _invoice_event(fake_stripe, "evt_2", 101)
    report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert handled == ["evt_1", "evt_2", "evt_3"] and _tenant(db).event_cursor == "102:evt_3"
    assert report == PullReport(processed=3, skipped=0, failed_event_id=None)
    assert handled.scopes == [TID, TID, TID]
    assert kwargs_of(fake_stripe, "list_events_since") == {"created_gte": 99 - LOOKBACK_SECONDS,
                                                           "types": list(PULLED_EVENT_TYPES)}
    assert _recorded(db) == {"evt_1", "evt_2", "evt_3"}


def test_failing_event_stops_page_and_is_retried_next_tick(db, selfserve, fake_stripe, monkeypatch, caplog):
    _cursor(db)
    _three_acme_events(fake_stripe)
    handled, failures = [], {"evt_2": RuntimeError("Stripe said sk_test_secret is bad")}

    def flaky(db, gateway, event, *, now, tenant_id=None):
        exc = failures.pop(event["id"], None)
        if exc is not None:
            raise exc
        handled.append(event["id"])
        return "ignored"

    monkeypatch.setattr(webhooks, "handle_event", flaky)
    with caplog.at_level(logging.INFO):
        r1 = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert r1.failed_event_id == "evt_2" and _tenant(db).event_cursor == "100:evt_1"
    assert r1.processed == 1 and handled == ["evt_1"]
    assert not db.scalar(select(BillingEvent).where(BillingEvent.stripe_event_id.in_(["evt_2", "evt_3"])))
    assert "evt_2" in caplog.text and "invoice.created" in caplog.text
    assert "sk_test" not in caplog.text and "is bad" not in caplog.text  # event id and type only, never the error text

    r2 = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert r2.processed == 2 and _tenant(db).event_cursor == "102:evt_3"
    assert r2.failed_event_id is None and event_pull._failures == {}  # a later success clears the failure count
    assert handled == ["evt_1", "evt_2", "evt_3"]  # the failed event first, nothing after it skipped, evt_1 not redone
    assert _recorded(db) == {"evt_1", "evt_2", "evt_3"}


def _beta(db) -> EndCustomer:
    db.add(Tenant(id=BETA, name="Beta Labs", source="self_serve", usage_unit="requests", event_cursor="99:"))
    ec = EndCustomer(tenant_id=BETA, external_ref="beta_c1", name="Beta Client", country="US", plan_key="starter",
                     stripe_customer_id="cus_beta1", stripe_subscription_id="sub_beta1",
                     period_start=ts("2026-12-10"), period_end=ts("2027-01-10"))
    db.add(ec)
    db.commit()
    return ec


def test_other_tenants_unaffected_by_failure(db_engine, selfserve, monkeypatch):
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        _cursor(db)
        _beta(db)
    acme, beta = FakeStripeGateway(), FakeStripeGateway()
    _three_acme_events(acme)
    for i, created in ((1, 100), (2, 101), (3, 102)):
        _invoice_event(beta, f"evt_b{i}", created, customer="cus_beta1")
    handled = []

    def acme_fails_on_evt_2(db, gateway, event, *, now, tenant_id=None):
        if event["id"] == "evt_2":
            raise RuntimeError("boom")
        handled.append((tenant_id, event["id"]))
        return "ignored"

    monkeypatch.setattr(webhooks, "handle_event", acme_fails_on_evt_2)
    result = tick_all(factory, now=NOW, resolve=lambda db, tid: {TID: acme, BETA: beta}.get(tid))
    with factory() as db:
        assert db.get(Tenant, TID).event_cursor == "100:evt_1"
        assert db.get(Tenant, BETA).event_cursor == "102:evt_b3"
    assert handled == [(TID, "evt_1"), (BETA, "evt_b1"), (BETA, "evt_b2"), (BETA, "evt_b3")]
    assert result["tenants"][TID]["pulled"] == {"processed": 1, "skipped": 0, "failed_event_id": "evt_2"}
    assert result["tenants"][BETA]["pulled"] == {"processed": 3, "skipped": 0, "failed_event_id": None}
    assert all(kw["created_gte"] == 39 for name, kw in beta.calls if name == "list_events_since")


def test_duplicate_event_is_skipped_and_cursor_advances(db, selfserve, fake_stripe, handled):
    _cursor(db)
    _invoice_event(fake_stripe, "evt_1", 100)
    db.add(BillingEvent(stripe_event_id="evt_1", event_type="invoice.created", status="received"))
    db.commit()
    report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert handled == [] and _tenant(db).event_cursor == "100:evt_1"
    assert report == PullReport(processed=0, skipped=1, failed_event_id=None)


def test_foreign_tenant_event_is_ignored_and_not_recorded(db, tenant, selfserve, fake_stripe):
    fake_stripe.add_draft_invoice("in_bf", "cus_bluefin", 100, 12_000, ts("2026-12-10"), ts("2027-01-10"))
    ev = _invoice_event(fake_stripe, "evt_bf", 100, customer="cus_bluefin", invoice_id="in_bf")
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=TID) == "foreign"
    assert not any(m == "hold_invoice" for m, _ in fake_stripe.calls) and db.scalar(select(BillingEvent)) is None
    assert fake_stripe.calls == []  # not even read with the acme gateway
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=None) != "duplicate"  # the webhook path still handles it for aurva
    assert db.get(InvoiceVerification, "in_bf").tenant_id == "aurva" and "in_bf" in fake_stripe.held
    assert _recorded(db) == {"evt_bf"}


def test_checkout_metadata_for_other_tenant_is_ignored(db, tenant, selfserve, fake_stripe):
    fake_stripe.add_subscription("sub_h", "cus_harbor", ["price_platform", "price_std"], ts("2026-12-12"),
                                 ts("2027-01-12"))
    ev = fake_stripe.add_event("evt_co", "checkout.session.completed", 100, {
        "customer": "cus_harbor", "subscription": "sub_h",
        "metadata": {"tenant_id": "aurva", "external_ref": "cc_harbor", "name": "Harbor Telecare", "country": "GB"}})
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=TID) == "foreign"
    assert db.scalar(select(EndCustomer).where(EndCustomer.external_ref == "cc_harbor")) is None
    assert db.scalar(select(BillingEvent)) is None and fake_stripe.calls == []


def test_pull_without_cursor_is_noop(db, selfserve, fake_stripe):
    _invoice_event(fake_stripe, "evt_1", 100)
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW) == PullReport()
    assert fake_stripe.calls == [] and _recorded(db) == set()


# --- cursor ---------------------------------------------------------------------------------------------------

def test_cursor_round_trip():
    assert format_cursor(102, "evt_3") == "102:evt_3"
    assert parse_cursor("102:evt_3") == (102, "evt_3")
    assert parse_cursor("1765400000:") == (1765400000, None)  # as set when Stripe is connected
    assert parse_cursor(None) is None and parse_cursor("") is None
    assert parse_cursor("garbage") is None and parse_cursor("x:evt_1") is None


def test_unreadable_cursor_is_noop(db, selfserve, fake_stripe):
    _cursor(db, value="not-a-cursor")
    _invoice_event(fake_stripe, "evt_1", 100)
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW) == PullReport()
    assert fake_stripe.calls == []


def test_pull_lists_from_the_cursor_second_and_does_not_redo_the_cursor_event(db, selfserve, fake_stripe, handled):
    """Several events can share a second: the pull asks again from a minute before the cursor second; the cursor's own
    event is not redone and events already recorded are dropped by the event-id dedupe (and not counted again)."""
    _invoice_event(fake_stripe, "evt_0", 99)
    _invoice_event(fake_stripe, "evt_a", 100)
    _invoice_event(fake_stripe, "evt_b", 100)
    _invoice_event(fake_stripe, "evt_c", 100)
    for event_id in ("evt_0", "evt_a", "evt_b"):
        db.add(BillingEvent(stripe_event_id=event_id, event_type="invoice.created", status="received"))
    db.commit()
    _cursor(db, value="100:evt_b")
    report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert kwargs_of(fake_stripe, "list_events_since")["created_gte"] == 100 - LOOKBACK_SECONDS
    assert handled == ["evt_c"] and _tenant(db).event_cursor == "100:evt_c"
    assert report == PullReport(processed=1, skipped=0, failed_event_id=None)  # evt_0, evt_a: seen before the cursor


def test_an_event_listed_before_the_cursor_never_moves_it_back(db, selfserve, fake_stripe, handled):
    _invoice_event(fake_stripe, "evt_a", 100)
    _invoice_event(fake_stripe, "evt_b", 100)
    db.add(BillingEvent(stripe_event_id="evt_a", event_type="invoice.created", status="received"))
    db.commit()
    _cursor(db, value="100:evt_b")
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW) == PullReport()
    assert handled == [] and _tenant(db).event_cursor == "100:evt_b"


def test_pull_with_nothing_new_changes_nothing(db, selfserve, fake_stripe, handled):
    _invoice_event(fake_stripe, "evt_1", 100)
    _cursor(db, value="100:evt_1")
    report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert handled == [] and report == PullReport() and _tenant(db).event_cursor == "100:evt_1"


def test_foreign_event_moves_the_cursor_without_recording(db, tenant, selfserve, fake_stripe, handled):
    _cursor(db)
    _invoice_event(fake_stripe, "evt_bf", 100, customer="cus_bluefin")
    _invoice_event(fake_stripe, "evt_1", 101)
    report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert handled == ["evt_1"] and report == PullReport(processed=1, skipped=1, failed_event_id=None)
    assert _tenant(db).event_cursor == "101:evt_1" and _recorded(db) == {"evt_1"}


# --- mapping events to tenants ------------------------------------------------------------------------------

def _ev(etype, obj):
    return {"id": "evt_x", "type": etype, "created": 1, "data": {"object": obj}}


def test_event_tenant_maps_each_event_kind(db, tenant, selfserve):
    assert event_tenant(db, _ev("invoice.created", {"id": "in_1", "customer": "cus_acme1"})) == TID
    assert event_tenant(db, _ev("invoice.paid", {"id": "in_1", "customer": "cus_bluefin"})) == "aurva"
    assert event_tenant(db, _ev("invoice.finalized", {"id": "in_1", "customer": "cus_stranger"})) is None
    assert event_tenant(db, _ev("billing.alert.triggered", {"customer": "cus_acme1", "value": 2500})) == TID
    # subscriptions: by subscription id first, then by customer
    assert event_tenant(db, _ev("customer.subscription.updated", {"id": "sub_acme1", "customer": "cus_x"})) == TID
    assert event_tenant(db, _ev("customer.subscription.deleted", {"id": "sub_new", "customer": "cus_bluefin"})) == "aurva"
    assert event_tenant(db, _ev("customer.subscription.created", {"id": "sub_new", "customer": "cus_new"})) is None
    assert event_tenant(db, _ev("checkout.session.completed", {"metadata": {"tenant_id": TID}})) == TID
    assert event_tenant(db, _ev("checkout.session.completed", {"metadata": {}})) is None
    assert event_tenant(db, _ev("customer.created", {"id": "cus_acme1"})) is None


def test_webhook_leaves_a_selfserve_tenants_event_to_its_pull(db, tenant, selfserve, fake_stripe):
    """Shared Stripe account (ruling S-2 (2)): the platform webhook never acts for a self-serve tenant, so nothing
    runs on the platform key; nothing is recorded, so the tenant's own pull still processes it with its own key."""
    platform, acme = fake_stripe, FakeStripeGateway()
    acme.add_subscription("sub_acme1", "cus_acme1", ["price_growth_usage"], ts("2027-01-10"), ts("2027-02-10"))
    ev = acme.add_event("evt_sub", "customer.subscription.updated", 100, {"id": "sub_acme1", "customer": "cus_acme1"})
    assert process_event(db, platform, ev, now=NOW, tenant_id=None) == "foreign"
    assert platform.calls == [] and db.scalar(select(BillingEvent)) is None
    _cursor(db)
    assert pull_tenant_events(db, acme, tenant_id=TID, now=NOW).processed == 1
    assert kwargs_of(acme, "get_subscription") == {"subscription_id": "sub_acme1"}
    assert _tenant(db).event_cursor == "100:evt_sub" and _recorded(db) == {"evt_sub"}
    db.expire_all()
    assert db.get(EndCustomer, selfserve.customer.id).period_end == ts("2027-02-10")
    assert process_event(db, platform, ev, now=NOW, tenant_id=None) == "duplicate"  # a late webhook delivery
    assert platform.calls == []


@pytest.fixture()
def webhook_event(api, monkeypatch):
    import stripe
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_test")
    holder = {}
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda *a: holder["event"])
    return holder


def test_webhook_route_defers_a_selfserve_tenants_event(api, db, tenant, selfserve, fake_stripe, webhook_event):
    webhook_event["event"] = _ev("customer.subscription.updated", {"id": "sub_acme1", "customer": "cus_acme1"})
    r = api.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}")
    assert r.status_code == 200 and r.json() == {"received": True, "duplicate": False, "deferred": True}
    assert fake_stripe.calls == [] and _recorded(db) == set()


def test_webhook_route_still_handles_aurvas_events(api, db, tenant, selfserve, fake_stripe, webhook_event):
    fake_stripe.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], ts("2027-01-10"), ts("2027-02-10"))
    webhook_event["event"] = {**_ev("customer.subscription.updated", {"id": "sub_bluefin", "customer": "cus_bluefin"}),
                              "id": "evt_aurva"}
    r = api.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}")
    assert r.status_code == 200 and r.json() == {"received": True, "duplicate": False}
    assert kwargs_of(fake_stripe, "get_subscription") == {"subscription_id": "sub_bluefin"}
    r = api.post("/api/v1/billing/webhook", headers={"Stripe-Signature": "t"}, content=b"{}")
    assert r.json() == {"received": True, "duplicate": True}


def test_pull_leaves_platform_billing_events_to_the_webhook(db, selfserve, fake_stripe, handled):
    """MarginPulse's own billing (a platform Stripe customer) is never consumed by a tenant's pull."""
    db.add(StripeCustomer(customer_id="demo", stripe_customer_id="cus_platform_demo"))
    db.commit()
    ev = _invoice_event(fake_stripe, "evt_plat", 100, customer="cus_platform_demo", etype="invoice.paid")
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=TID) == "foreign"
    assert handled == [] and _recorded(db) == set()


def test_pulled_event_never_touches_legacy_platform_billing(db, tenant, selfserve, fake_stripe):
    """Event payloads from a tenant's own account can't attribute anything to another MarginPulse customer."""
    ev = fake_stripe.add_event("evt_meta", "invoice.paid", 100, {
        "id": "in_acme", "customer": "cus_acme1", "status": "paid", "metadata": {"customer_id": "aurva"}})
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=TID) == "ignored"
    row = db.scalar(select(BillingEvent).where(BillingEvent.stripe_event_id == "evt_meta"))
    assert row.customer_id is None and db.get(TenantBilling, "aurva") is None


def test_process_event_rolls_back_and_records_nothing_when_the_handler_fails(db, selfserve, fake_stripe):
    ev = _invoice_event(fake_stripe, "evt_1", 100)  # no such invoice in the fake: get_invoice raises
    with pytest.raises(KeyError):
        process_event(db, fake_stripe, ev, now=NOW, tenant_id=TID)
    assert _recorded(db) == set()


# --- tenant guards in the handlers ---------------------------------------------------------------------------

def test_handlers_ignore_another_tenants_objects_when_scoped(db, tenant, selfserve, fake_stripe):
    db.add(InvoiceVerification(stripe_invoice_id="in_aurva", tenant_id="aurva",
                               end_customer_id=tenant.customers["bluefin"].id, period_start=0, period_end=1,
                               status="held"))
    db.commit()
    fake_stripe.add_subscription("sub_bluefin", "cus_bluefin", ["price_std"], ts("2027-01-10"), ts("2027-02-10"))
    fake_stripe.add_subscription("sub_h", "cus_harbor", ["price_platform", "price_std"], 0, 1)
    scoped = {
        "invoice.created": {"id": "in_bf", "customer": "cus_bluefin"},
        "invoice.paid": {"id": "in_aurva", "customer": "cus_bluefin"},
        "invoice.payment_failed": {"id": "in_aurva", "customer": "cus_bluefin"},
        "customer.subscription.updated": {"id": "sub_bluefin", "customer": "cus_bluefin"},
        "checkout.session.completed": {"customer": "cus_harbor", "subscription": "sub_h", "metadata": {
            "tenant_id": "aurva", "external_ref": "cc_harbor", "name": "Harbor", "country": "GB"}},
    }
    for etype, obj in scoped.items():
        assert handle_event(db, fake_stripe, _ev(etype, obj), now=NOW, tenant_id=TID) == "ignored", etype
    assert fake_stripe.calls == []
    assert db.get(InvoiceVerification, "in_aurva").status == "held"
    assert tenant.customers["bluefin"].period_end == ts("2027-01-10")
    assert db.scalar(select(EndCustomer).where(EndCustomer.external_ref == "cc_harbor")) is None


def test_scoped_handlers_still_act_on_the_tenants_own_objects(db, selfserve, fake_stripe):
    fake_stripe.add_subscription("sub_acme1", "cus_acme1", ["price_growth_usage"], ts("2027-01-10"), ts("2027-02-10"))
    ev = _ev("customer.subscription.updated", {"id": "sub_acme1", "customer": "cus_acme1"})
    assert handle_event(db, fake_stripe, ev, now=NOW, tenant_id=TID) == "subscription"
    assert db.get(EndCustomer, selfserve.customer.id).period_end == ts("2027-02-10")
    fake_stripe.add_draft_invoice("in_acme", "cus_acme1", 1000, 1200, ts("2026-12-10"), ts("2027-01-10"),
                                  billing_reason="manual")
    inv = _ev("invoice.created", {"id": "in_acme", "customer": "cus_acme1"})
    assert handle_event(db, fake_stripe, inv, now=NOW, tenant_id=TID) == "verification"
    assert db.get(InvoiceVerification, "in_acme").tenant_id == TID


# --- worker --------------------------------------------------------------------------------------------------

def test_tick_all_pulls_only_selfserve_tenants_on_their_own_key(db, db_factory, tenant, selfserve, monkeypatch):
    built: dict[str, FakeStripeGateway] = {}
    monkeypatch.setattr(stripe_gateway, "build_gateway", lambda key: built.setdefault(key, FakeStripeGateway()))
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_platform")
    db.get(Tenant, "aurva").event_cursor = "99:"  # even with a cursor, a seeded tenant stays on webhooks
    db.commit()
    tick_all(db_factory, now=NOW)
    assert not any(n == "list_events_since" for n, _ in built["sk_test_platform"].calls)
    assert "sk_test_acme" not in built  # acme has no key yet: skipped, never pulled on the platform key
    connect_key(db, TID, "sk_test_acme")
    _cursor(db)
    tick_all(db_factory, now=NOW + 5)
    assert kwargs_of(built["sk_test_acme"], "list_events_since") == {"created_gte": 39,
                                                                     "types": list(PULLED_EVENT_TYPES)}
    assert not any(n == "list_events_since" for n, _ in built["sk_test_platform"].calls)


def test_tick_all_without_pull_does_not_pull(db, db_factory, selfserve, fake_stripe):
    _cursor(db)
    result = tick_all(db_factory, now=NOW, pull=False, resolve=lambda db, tid: {TID: fake_stripe}.get(tid))
    assert result["tenants"][TID]["pulled"] is None
    assert not any(n == "list_events_since" for n, _ in fake_stripe.calls)


def test_a_failing_list_call_is_isolated(db, db_factory, selfserve, fake_stripe):
    _cursor(db)
    fake_stripe.fail_next["list_events_since"] = RuntimeError("Stripe down")
    result = tick_all(db_factory, now=NOW, resolve=lambda db, tid: {TID: fake_stripe}.get(tid))
    assert result["tenants"][TID]["pulled"] is None and _tenant(db).event_cursor == "99:"


def test_event_pull_interval_setting():
    assert settings.event_pull_seconds == 5


# --- fix round 1: bounded skip of a permanently failing event, lookback ----------------------------------------

def _always_failing(monkeypatch, event_id: str, exc: Exception) -> list[str]:
    """`event_id` always raises `exc`; every other event is handled (ids recorded)."""
    handled: list[str] = []

    def handler(db, gateway, event, *, now, tenant_id=None):
        if event["id"] == event_id:
            raise exc
        handled.append(event["id"])
        return "ignored"

    monkeypatch.setattr(webhooks, "handle_event", handler)
    return handled


def _missing(message="No such invoice: 'in_evt_2'; secret sk_test_leak"):
    return stripe.InvalidRequestError(message, "id", code="resource_missing")


def test_permanent_failure_is_retried_below_the_attempt_limit(db, selfserve, fake_stripe, monkeypatch, caplog):
    _cursor(db)
    _three_acme_events(fake_stripe)
    handled = _always_failing(monkeypatch, "evt_2", _missing())
    n, window = settings.event_skip_after_attempts, settings.event_skip_after_seconds
    with caplog.at_level(logging.WARNING, logger="app.event_pull"):
        for attempt in range(n - 1):  # long past the time window, but too few attempts
            report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + attempt * 10 * window)
            assert report.failed_event_id == "evt_2"
    assert _tenant(db).event_cursor == "100:evt_1" and handled == ["evt_1"]
    assert _recorded(db) == {"evt_1"} and db.scalar(select(AuditEvent)) is None
    assert len(caplog.records) == 1  # logged on the first failure (and every Nth), not every tick


def test_permanent_failure_is_retried_within_the_time_window(db, selfserve, fake_stripe, monkeypatch):
    _cursor(db)
    _three_acme_events(fake_stripe)
    handled = _always_failing(monkeypatch, "evt_2", _missing())
    n, window = settings.event_skip_after_attempts, settings.event_skip_after_seconds
    for _ in range(n + 3):  # plenty of attempts, all within the window
        assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW).failed_event_id == "evt_2"
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + window - 1).failed_event_id == "evt_2"
    assert _tenant(db).event_cursor == "100:evt_1" and handled == ["evt_1"] and _recorded(db) == {"evt_1"}


def test_permanent_failure_is_skipped_after_bounded_retries(db, selfserve, fake_stripe, monkeypatch, caplog):
    _cursor(db)
    _three_acme_events(fake_stripe)
    handled = _always_failing(monkeypatch, "evt_2", _missing())
    n, window = settings.event_skip_after_attempts, settings.event_skip_after_seconds
    for attempt in range(n - 1):
        pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + attempt)
    with caplog.at_level(logging.WARNING, logger="app.event_pull"):
        report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + window)  # attempt N, window passed
    assert report == PullReport(processed=1, skipped=1, failed_event_id=None)
    assert handled == ["evt_1", "evt_3"]  # the events after it are processed in the same pull
    assert _tenant(db).event_cursor == "102:evt_3"
    skipped = db.scalar(select(BillingEvent).where(BillingEvent.stripe_event_id == "evt_2"))
    assert (skipped.status, skipped.event_type, skipped.data_json, skipped.customer_id) == (
        "skipped", "invoice.created", "{}", None)
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "stripe.event_skipped"))
    assert (audit.tenant_id, audit.actor, audit.actor_kind) == (TID, "event_pull", "system")
    assert json.loads(audit.details_json) == {"event_id": "evt_2", "type": "invoice.created",
                                              "error_type": "InvalidRequestError", "attempts": n}
    for text in (audit.details_json, caplog.text):
        assert "sk_test" not in text and "No such invoice" not in text  # never the exception text
    assert "evt_2" in caplog.text
    assert event_pull._failures == {}
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + window + 5) == PullReport()


@pytest.mark.parametrize("exc", [
    stripe.RateLimitError("Too many requests"),
    stripe.APIConnectionError("Network down"),
    stripe.APIError("Stripe 500"),
    OperationalError("SELECT 1", {}, Exception("database is locked")),
], ids=["rate_limit", "connection", "api_5xx", "db_operational"])
def test_transient_failures_are_never_skipped(db, selfserve, fake_stripe, monkeypatch, exc):
    _cursor(db)
    _three_acme_events(fake_stripe)
    handled = _always_failing(monkeypatch, "evt_2", exc)
    window = settings.event_skip_after_seconds
    for attempt in range(3 * settings.event_skip_after_attempts):
        report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + attempt * 2 * window)
        assert report.failed_event_id == "evt_2"
    assert _tenant(db).event_cursor == "100:evt_1" and handled == ["evt_1"]
    assert _recorded(db) == {"evt_1"} and db.scalar(select(AuditEvent)) is None


def test_a_webhook_copy_of_a_skipped_event_is_a_duplicate(db, selfserve, fake_stripe, monkeypatch):
    _cursor(db)
    ev = _invoice_event(fake_stripe, "evt_2", 101)
    _always_failing(monkeypatch, "evt_2", _missing())
    for attempt in range(settings.event_skip_after_attempts):
        pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + attempt * settings.event_skip_after_seconds)
    assert _tenant(db).event_cursor == "101:evt_2"
    platform = FakeStripeGateway()
    assert process_event(db, platform, ev, now=NOW, tenant_id=None) == "duplicate"
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=TID) == "duplicate"
    assert platform.calls == []


def test_a_skipped_lookback_event_never_moves_the_cursor_back(db, selfserve, fake_stripe, monkeypatch):
    _invoice_event(fake_stripe, "evt_late", 95)
    _invoice_event(fake_stripe, "evt_1", 100)
    db.add(BillingEvent(stripe_event_id="evt_1", event_type="invoice.created", status="received"))
    db.commit()
    _cursor(db, value="100:evt_1")
    _always_failing(monkeypatch, "evt_late", _missing())
    for attempt in range(settings.event_skip_after_attempts):
        pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW + attempt * settings.event_skip_after_seconds)
    assert db.scalar(select(BillingEvent).where(BillingEvent.stripe_event_id == "evt_late")).status == "skipped"
    assert _tenant(db).event_cursor == "100:evt_1"


def test_lookback_processes_a_late_visible_event_once(db, selfserve, fake_stripe, handled):
    _cursor(db)
    _invoice_event(fake_stripe, "evt_1", 100)
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW).processed == 1
    assert _tenant(db).event_cursor == "100:evt_1"
    _invoice_event(fake_stripe, "evt_late", 100 - LOOKBACK_SECONDS)  # became visible after the cursor passed it
    _invoice_event(fake_stripe, "evt_too_old", 100 - LOOKBACK_SECONDS - 1)
    report = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert kwargs_of(fake_stripe, "list_events_since")["created_gte"] == 100 - LOOKBACK_SECONDS
    assert report == PullReport(processed=1) and handled == ["evt_1", "evt_late"]
    assert _tenant(db).event_cursor == "100:evt_1"  # the cursor never moves back
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW) == PullReport()  # processed once
    assert handled == ["evt_1", "evt_late"] and _recorded(db) == {"evt_1", "evt_late"}


def test_lookback_before_a_new_cursor_never_moves_it_back_in_time(db, selfserve, fake_stripe, handled):
    """At connect the cursor is "<connected at>:"; an earlier event in the lookback is processed (deduped) but the
    cursor stays at the connect second until an event at or after it is processed."""
    _cursor(db, value="100:")
    _invoice_event(fake_stripe, "evt_before", 70)
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW) == PullReport(processed=1)
    assert _tenant(db).event_cursor == "100:"
    _invoice_event(fake_stripe, "evt_after", 101)
    assert pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW) == PullReport(processed=1)
    assert _tenant(db).event_cursor == "101:evt_after" and handled == ["evt_before", "evt_after"]


def test_lookback_never_lists_before_zero(db, selfserve, fake_stripe):
    _cursor(db, value="10:")
    pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert kwargs_of(fake_stripe, "list_events_since")["created_gte"] == 0


def test_skip_settings_defaults():
    assert settings.event_skip_after_attempts == 5 and settings.event_skip_after_seconds == 120
