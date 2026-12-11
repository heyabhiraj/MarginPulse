"""Stripe event intake: connects Stripe events to invoice verification and customer onboarding.

Events arrive two ways (self-serve spec §3): the platform webhook (seeded tenants such as Aurva, platform key) and each
self-serve tenant's event pull (`app.event_pull`, that tenant's own key). Both go through `process_event`, which maps
the event to the tenant that owns it before anything acts on it, and only the owner's intake processes it:
- an event a self-serve tenant owns is processed only by that tenant's pull;
- an event a seeded tenant owns, MarginPulse's own platform billing and an event no tenant owns yet go to the webhook
  (a pull still processes an unowned event of its own account; the event-id dedupe makes the overlap harmless).
An event that belongs to another intake is "foreign": nothing is recorded, so its owner still processes it.

Handlers read only ids, `customer`, `metadata` and alert fields from payloads and re-fetch objects with the pinned
client: pulled events carry the account's default API version (spike T0 Q3).
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import alerts, verification
from app.audit import record_audit
from app.models import (BillingEvent, EndCustomer, InvoiceVerification, PricingPlan, StripeCustomer, Tenant,
                        TenantBilling)
from app.stripe_gateway import StripeGateway

log = logging.getLogger(__name__)

ONBOARDING_KEYS = ("tenant_id", "external_ref", "name", "country")
DUPLICATE, FOREIGN = "duplicate", "foreign"
SNAPSHOT_FIELDS = ("id", "status", "number", "currency", "amount_paid", "amount_due",
                   "hosted_invoice_url", "invoice_pdf", "current_period_end", "period_end")


def _ref(value) -> str | None:
    """A Stripe reference that may be an id string or an expanded object."""
    if isinstance(value, dict):
        return value.get("id")
    return value or None


def _object(event: dict) -> dict:
    return (event.get("data") or {}).get("object") or {}


def _customer_tenant(db: Session, stripe_customer_id: str | None) -> str | None:
    if not stripe_customer_id:
        return None
    return db.scalars(select(EndCustomer.tenant_id)
                      .where(EndCustomer.stripe_customer_id == stripe_customer_id)).first()


def _subscription_tenant(db: Session, sub: dict) -> str | None:
    """By subscription id, then by customer (a customer's new subscription before it is stored)."""
    sub_id = _ref(sub.get("id"))
    if sub_id:
        owner = db.scalars(select(EndCustomer.tenant_id)
                           .where(EndCustomer.stripe_subscription_id == sub_id)).first()
        if owner is not None:
            return owner
    return _customer_tenant(db, _ref(sub.get("customer")))


def event_tenant(db: Session, event: dict) -> str | None:
    """The tenant whose end customer (or Checkout) a Stripe event is about, or None when no tenant owns it yet."""
    etype = event.get("type") or ""
    obj = _object(event)
    if etype == "checkout.session.completed":
        return (obj.get("metadata") or {}).get("tenant_id") or None
    if etype.startswith("customer.subscription."):
        return _subscription_tenant(db, obj)
    if etype.startswith("invoice.") or etype == "billing.alert.triggered":
        return _customer_tenant(db, _ref(obj.get("customer")))
    return None


def subscription_period(sub: dict) -> tuple[int | None, int | None]:
    """Billing period of a subscription object. Basil+ Stripe API versions keep it on the items."""
    items = (sub.get("items") or {}).get("data") or []
    first = items[0] if items else {}
    start = first.get("current_period_start") or sub.get("current_period_start")
    end = first.get("current_period_end") or sub.get("current_period_end")
    return start, end


def apply_legacy_billing(db: Session, event: dict, tenant: str | None) -> None:
    """Legacy per-tenant TenantBilling state (subscription/payment status). Adds to the session; does not commit."""
    if not tenant:
        return
    data = event.get("data", {}).get("object", {})
    event_type = event["type"]
    state = db.get(TenantBilling, tenant) or TenantBilling(customer_id=tenant)
    if event_type.startswith("customer.subscription."):
        state.stripe_subscription_id = data.get("id")
        state.subscription_status = str(data.get("status") or ("canceled" if event_type == "customer.subscription.deleted" else "unknown"))
        _, period_end = subscription_period(data)
        state.current_period_end = datetime.fromtimestamp(period_end, timezone.utc) if period_end else None
    elif event_type in ("invoice.paid", "invoice.payment_succeeded"):
        state.payment_status = "paid"
    elif event_type == "invoice.payment_failed":
        state.payment_status = "payment_failed"
        if state.subscription_status == "active":
            state.subscription_status = "past_due"
    if db.get(TenantBilling, tenant) is None:
        db.add(state)


def _plan_metered_ids(plan: PricingPlan) -> set[str]:
    """The plan's current metered price and those of its earlier versions (archived prices still carry subscriptions)."""
    ids = {plan.stripe_metered_price_id, *(e.get("metered_price_id") for e in plan.previous_prices or [])}
    return {i for i in ids if i}


def _onboard(db: Session, gateway: StripeGateway, session: dict, scope: str | None = None) -> str:
    """`scope`: only onboard for this tenant (a pulled event); a Checkout of another tenant is ignored."""
    meta = session.get("metadata") or {}
    if not all(meta.get(k) for k in ONBOARDING_KEYS) or not session.get("subscription") or not session.get("customer"):
        return "ignored"
    if scope is not None and meta["tenant_id"] != scope:
        return "ignored"
    tenant_id, ref = meta["tenant_id"], meta["external_ref"]
    if db.scalar(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id, EndCustomer.external_ref == ref)):
        return "ignored"
    if db.scalar(select(EndCustomer).where(EndCustomer.stripe_customer_id == session["customer"])):
        return "ignored"
    sub = gateway.get_subscription(session["subscription"])
    plans = db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == tenant_id)).all()
    wanted = meta.get("plan_key")
    candidates = [p for p in plans if p.plan_key == wanted] if wanted else []
    plan = next((p for p in [*candidates, *plans] if set(sub.price_ids) & _plan_metered_ids(p)), None)
    if plan is None:
        log.warning("checkout.session.completed for %s/%s matches no pricing plan; ignored", tenant_id, ref)
        return "ignored"
    ec = EndCustomer(
        tenant_id=tenant_id, external_ref=ref, name=meta["name"], country=meta["country"], plan_key=plan.plan_key,
        stripe_customer_id=session["customer"], stripe_subscription_id=sub.id, stripe_clock_id=sub.test_clock,
        period_start=sub.period_start, period_end=sub.period_end)
    db.add(ec)
    try:
        db.flush()
        record_audit(db, tenant_id=tenant_id, actor="stripe", actor_kind="system", action="customer.onboarded",
                     subject_type="end_customer", subject_id=ec.id,
                     details={"external_ref": ref, "plan_key": plan.plan_key, "stripe_customer_id": ec.stripe_customer_id})
        db.commit()
    except IntegrityError:  # concurrent delivery of the same event
        db.rollback()
        return "ignored"
    return "onboarded"


def _subscription_changed(db: Session, gateway: StripeGateway, sub: dict, scope: str | None = None) -> str:
    """Re-fetch the subscription from Stripe: a delayed older event must never regress the stored period.

    Updates the vendor's EndCustomer only; TenantBilling (MarginPulse self-billing) is a separate domain.
    `scope`: only this tenant's end customers (a pulled event); another tenant's subscription is not even fetched.
    """
    if not sub.get("id"):
        return "ignored"
    if scope is not None and _subscription_tenant(db, sub) != scope:
        return "ignored"
    live = gateway.get_subscription(sub["id"])
    where = [] if scope is None else [EndCustomer.tenant_id == scope]
    ec = db.scalar(select(EndCustomer).where(EndCustomer.stripe_subscription_id == live.id, *where))
    if ec is None:
        ec = db.scalar(select(EndCustomer).where(EndCustomer.stripe_customer_id == live.customer, *where))
    if ec is None:
        return "ignored"
    ec.period_start = live.period_start
    ec.period_end = live.period_end
    db.commit()
    return "subscription"


def _verification(db: Session, invoice_id: str, scope: str | None) -> InvoiceVerification | None:
    row = db.get(InvoiceVerification, invoice_id)
    if row is None or (scope is not None and row.tenant_id != scope):
        return None
    return row


def handle_event(db: Session, gateway: StripeGateway, event: dict, *, now: int, tenant_id: str | None = None) -> str:
    """Dispatch one verified Stripe event. Returns an outcome tag; exceptions propagate so Stripe retries.

    `tenant_id` (a pulled event) scopes every handler to that tenant: another tenant's invoice, subscription or
    Checkout is ignored without a Stripe call. None (the platform webhook) keeps the unscoped behaviour.
    """
    etype = event.get("type")
    obj = event.get("data", {}).get("object", {})
    if etype == "invoice.created":
        if tenant_id is not None and _customer_tenant(db, _ref(obj.get("customer"))) != tenant_id:
            return "ignored"
        return "verification" if verification.on_invoice_created(db, gateway, invoice_id=obj["id"], now=now) else "ignored"
    if etype == "invoice.paid":
        if _verification(db, obj["id"], tenant_id) is None:
            return "ignored"
        verification.mark_paid(db, invoice_id=obj["id"], card_last4=gateway.get_invoice(obj["id"]).card_last4)
        return "paid"
    if etype == "invoice.payment_failed":
        if _verification(db, obj["id"], tenant_id) is None:
            return "ignored"
        verification.mark_payment_failed(db, invoice_id=obj["id"])
        return "verification"
    if etype == "invoice.finalized":
        # MarginPulse finalizes the invoices it verified itself (then pays or sends them), so this is mostly Stripe's
        # echo, only tagged and recorded. A card invoice finalized outside MarginPulse is caught when invoice.paid
        # arrives or on recheck; an unverified net-N one is flagged here (one read, no Stripe write).
        if _verification(db, obj["id"], tenant_id) is None:
            return "ignored"
        verification.on_invoice_finalized(db, gateway, invoice_id=obj["id"], now=now)
        return "finalized"
    if etype == "checkout.session.completed":
        return _onboard(db, gateway, obj, tenant_id)
    if etype in ("customer.subscription.updated", "customer.subscription.deleted"):
        return _subscription_changed(db, gateway, obj, tenant_id)
    if etype == "billing.alert.triggered":
        return alerts.on_alert_triggered(db, event, tenant_id=tenant_id)
    return "ignored"


def _recorded(db: Session, event_id: str) -> bool:
    return db.scalar(select(BillingEvent.id).where(BillingEvent.stripe_event_id == event_id)) is not None


def _pulls_its_events(db: Session, tenant_id: str) -> bool:
    tenant = db.get(Tenant, tenant_id)
    return tenant is not None and tenant.source == "self_serve"


def _platform_billing_customer(db: Session, obj: dict) -> str | None:
    """The MarginPulse customer whose own platform subscription this Stripe customer pays for, if any."""
    stripe_customer_id = _ref(obj.get("customer"))
    if not stripe_customer_id:
        return None
    return db.scalar(select(StripeCustomer.customer_id)
                     .where(StripeCustomer.stripe_customer_id == stripe_customer_id))


def _is_foreign(db: Session, event: dict, tenant_id: str | None) -> bool:
    owner = event_tenant(db, event)
    if tenant_id is None:  # the platform webhook: a self-serve tenant's event is left to that tenant's pull
        return owner is not None and _pulls_its_events(db, owner)
    if owner is not None:
        return owner != tenant_id
    return _platform_billing_customer(db, _object(event)) is not None  # MarginPulse's own billing: the webhook's


def process_event(db: Session, gateway: StripeGateway | None, event: dict, *, now: int, tenant_id: str | None) -> str:
    """Process one Stripe event at most once (deduped by event id) for the intake it belongs to.

    `tenant_id`: the self-serve tenant whose pull fetched the event with `gateway` (its own key); None for the platform
    webhook (`gateway` is the platform key, or None when it isn't configured: the event is recorded unhandled).
    Returns "duplicate" (already processed), "foreign" (another intake's event: nothing recorded) or the handler's
    outcome. A failing handler rolls back and re-raises: nothing is recorded, so the event is retried.

    MarginPulse's own platform billing (legacy `TenantBilling`, `BillingEvent.customer_id`) is read only from webhook
    events: a pulled event comes from a tenant's own account, so its metadata never attributes anything to anyone.
    """
    if _recorded(db, event["id"]):
        return DUPLICATE
    if _is_foreign(db, event, tenant_id):
        return FOREIGN
    outcome = "ignored"
    if gateway is not None:
        try:
            outcome = handle_event(db, gateway, event, now=now, tenant_id=tenant_id)
        except Exception:
            db.rollback()  # no BillingEvent row: the retry must be processed, not deduplicated
            raise
    data = _object(event)
    event_type = event["type"]
    customer = None
    if tenant_id is None:
        customer = (data.get("metadata") or {}).get("customer_id") or _platform_billing_customer(db, data)
    db.add(BillingEvent(
        stripe_event_id=event["id"], event_type=event_type, customer_id=customer,
        status=str(data.get("status") or ("paid" if event_type in ("invoice.paid", "invoice.payment_succeeded") else "payment_failed" if event_type == "invoice.payment_failed" else "received")),
        data_json=json.dumps({field: data[field] for field in SNAPSHOT_FIELDS if field in data}),
    ))
    apply_legacy_billing(db, event, customer)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if _recorded(db, event["id"]):  # a concurrent delivery of the same event won
            return DUPLICATE
        raise
    return outcome
