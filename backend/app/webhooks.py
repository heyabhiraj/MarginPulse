"""Stripe webhook dispatcher: connects Stripe events to invoice verification and customer onboarding."""

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import verification
from app.audit import record_audit
from app.models import EndCustomer, InvoiceVerification, PricingPlan, TenantBilling
from app.stripe_gateway import StripeGateway

log = logging.getLogger(__name__)

ONBOARDING_KEYS = ("tenant_id", "external_ref", "name", "country")


def subscription_period(sub: dict) -> tuple[int | None, int | None]:
    """Billing period of a subscription object. Basil+ Stripe API versions keep it on the items."""
    items = (sub.get("items") or {}).get("data") or []
    first = items[0] if items else {}
    start = first.get("current_period_start") or sub.get("current_period_start")
    end = first.get("current_period_end") or sub.get("current_period_end")
    return start, end


def _set_subscription_state(db: Session, tenant: str, sub_id: str | None, status: str, period_end: int | None) -> None:
    state = db.get(TenantBilling, tenant)
    if state is None:
        state = TenantBilling(customer_id=tenant)
        db.add(state)
    state.stripe_subscription_id = sub_id
    state.subscription_status = status
    state.current_period_end = datetime.fromtimestamp(period_end, timezone.utc) if period_end else None


def apply_legacy_billing(db: Session, event: dict, tenant: str | None) -> None:
    """Legacy per-tenant TenantBilling state (subscription/payment status). Adds to the session; does not commit."""
    if not tenant:
        return
    data = event.get("data", {}).get("object", {})
    event_type = event["type"]
    state = db.get(TenantBilling, tenant) or TenantBilling(customer_id=tenant)
    if event_type.startswith("customer.subscription."):
        _, period_end = subscription_period(data)
        status = str(data.get("status") or ("canceled" if event_type == "customer.subscription.deleted" else "unknown"))
        _set_subscription_state(db, tenant, data.get("id"), status, period_end)
        return
    elif event_type in ("invoice.paid", "invoice.payment_succeeded"):
        state.payment_status = "paid"
    elif event_type == "invoice.payment_failed":
        state.payment_status = "payment_failed"
        if state.subscription_status == "active":
            state.subscription_status = "past_due"
    if db.get(TenantBilling, tenant) is None:
        db.add(state)


def _onboard(db: Session, gateway: StripeGateway, session: dict) -> str:
    meta = session.get("metadata") or {}
    if not all(meta.get(k) for k in ONBOARDING_KEYS) or not session.get("subscription") or not session.get("customer"):
        return "ignored"
    tenant_id, ref = meta["tenant_id"], meta["external_ref"]
    if db.scalar(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id, EndCustomer.external_ref == ref)):
        return "ignored"
    if db.scalar(select(EndCustomer).where(EndCustomer.stripe_customer_id == session["customer"])):
        return "ignored"
    sub = gateway.get_subscription(session["subscription"])
    plan = db.scalar(select(PricingPlan).where(
        PricingPlan.tenant_id == tenant_id, PricingPlan.stripe_metered_price_id.in_(sub.price_ids)))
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


def _subscription_changed(db: Session, gateway: StripeGateway, sub: dict) -> str:
    """Re-fetch the subscription from Stripe: a delayed older event must never regress the stored period."""
    if not sub.get("id"):
        return "ignored"
    live = gateway.get_subscription(sub["id"])
    ec = db.scalar(select(EndCustomer).where(EndCustomer.stripe_subscription_id == live.id))
    if ec is None:
        ec = db.scalar(select(EndCustomer).where(EndCustomer.stripe_customer_id == live.customer))
    if ec is None:
        return "ignored"
    ec.period_start = live.period_start
    ec.period_end = live.period_end
    _set_subscription_state(db, ec.tenant_id, live.id, live.status, live.period_end)
    db.commit()
    return "subscription"


def handle_event(db: Session, gateway: StripeGateway, event: dict, *, now: int) -> str:
    """Dispatch one verified Stripe event. Returns an outcome tag; exceptions propagate so Stripe retries."""
    etype = event.get("type")
    obj = event.get("data", {}).get("object", {})
    if etype == "invoice.created":
        return "verification" if verification.on_invoice_created(db, gateway, invoice_id=obj["id"], now=now) else "ignored"
    if etype == "invoice.paid":
        if db.get(InvoiceVerification, obj["id"]) is None:
            return "ignored"
        verification.mark_paid(db, invoice_id=obj["id"], card_last4=gateway.get_invoice(obj["id"]).card_last4)
        return "paid"
    if etype == "invoice.payment_failed":
        if db.get(InvoiceVerification, obj["id"]) is None:
            return "ignored"
        verification.mark_payment_failed(db, invoice_id=obj["id"])
        return "verification"
    if etype == "checkout.session.completed":
        return _onboard(db, gateway, obj)
    if etype in ("customer.subscription.updated", "customer.subscription.deleted"):
        return _subscription_changed(db, gateway, obj)
    return "ignored"
