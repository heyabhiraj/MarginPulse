import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.clock import get_now
from app.config import settings
from app.customers import FEE_PRICE_MISSING, fee_price_missing
from app.database import get_db
from app.deps import Principal, current_principal, require_finance_admin, require_session
from app.gateways import get_gateway, get_optional_gateway
from app.models import BillingEvent, EndCustomer, MarginPolicy, MeterBatch, PricingPlan, Tenant
from app.stripe_gateway import StripeGateway
from app.units import meter_event_name

log = logging.getLogger(__name__)
router = APIRouter()

UNKNOWN_COUNTRY = "ZZ"
STRIPE_CHECK_TTL_SECONDS = 60
_monotonic = time.monotonic
_stripe_checks: dict[str, tuple[float, StripeGateway, dict]] = {}  # tenant id -> (expires at, gateway, check)


class ModeBody(BaseModel):
    mode: Literal["shadow", "enforce"]


class CheckoutBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    country: str = Field(pattern=r"^[A-Za-z]{2}$")
    external_ref: str = Field(min_length=1, max_length=100)
    plan_key: str = Field(default="standard", min_length=1, max_length=30)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _policy(db: Session, tenant_id: str) -> MarginPolicy:
    policy = db.get(MarginPolicy, tenant_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="Margin policy not configured")
    return policy


PLATFORM_KEY_MISSING = "Add STRIPE_SECRET_KEY to .env"
PLATFORM_KEY_REJECTED = "Stripe rejected the key — check STRIPE_SECRET_KEY"
RECONNECT_KEY = "Reconnect your Stripe key in onboarding."  # self-serve: the key is the company's own, not .env's


def _stripe_check(gateway: StripeGateway | None, *, missing: str = PLATFORM_KEY_MISSING,
                  rejected: str = PLATFORM_KEY_REJECTED) -> dict:
    """Never raises and never echoes the key or raw exception text."""
    if gateway is None:
        return {"key": "stripe", "ok": False, "detail": missing}
    try:
        summary = gateway.account_summary()
        label = "Live mode" if summary.get("livemode") else "Test mode"
        return {"key": "stripe", "ok": True, "detail": f"{label} · {summary['id']}"}
    except Exception as exc:  # noqa: BLE001 - detail is deliberately generic
        log.warning("Stripe account check failed (%s)", type(exc).__name__)
        return {"key": "stripe", "ok": False, "detail": rejected}


def _cached_stripe_check(tenant_id: str, gateway: StripeGateway | None, **copy: str) -> dict:
    """`_stripe_check`, at most once a minute per tenant: the setup page polls every few seconds. Keyed on the
    gateway object too (one per Stripe key), so a newly connected key is checked at once."""
    if gateway is None:
        return _stripe_check(None, **copy)
    now = _monotonic()
    cached = _stripe_checks.get(tenant_id)
    if cached is not None and cached[1] is gateway and now < cached[0]:
        return dict(cached[2])
    check = _stripe_check(gateway, **copy)
    _stripe_checks[tenant_id] = (now + STRIPE_CHECK_TTL_SECONDS, gateway, check)
    return dict(check)


def _bootstrap_checks(policy: MarginPolicy, plans: dict[str, PricingPlan]) -> tuple[dict, dict]:
    """Seeded tenants: the catalog comes from make stripe-bootstrap (copy unchanged)."""
    plans_ok = all(k in plans and plans[k].stripe_metered_price_id for k in ("standard", "premium"))
    return (
        {"key": "meter", "ok": bool(policy.stripe_meter_id),
         "detail": "Meter voice_minutes connected" if policy.stripe_meter_id
         else "Meter voice_minutes not found — run make stripe-bootstrap"},
        {"key": "plans", "ok": plans_ok,
         "detail": "Standard, Premium synced" if plans_ok else "Run make stripe-bootstrap to create plans"},
    )


def _plan_builder_checks(tenant: Tenant, policy: MarginPolicy, plans: dict[str, PricingPlan]) -> tuple[dict, dict]:
    """Self-serve tenants: the first plan built creates the meter."""
    synced = sum(1 for p in plans.values() if p.stripe_metered_price_id)
    return (
        {"key": "meter", "ok": bool(policy.stripe_meter_id),
         "detail": f"Meter {meter_event_name(tenant)} connected" if policy.stripe_meter_id
         else "Create your first plan to set up the meter"},
        {"key": "plans", "ok": synced > 0,
         "detail": "Create your first plan" if synced == 0 else f"{synced} plan{'' if synced == 1 else 's'} synced"},
    )


@router.get("/api/v1/setup/status")
def setup_status(gateway: StripeGateway | None = Depends(get_optional_gateway), principal: Principal = Depends(current_principal),
                 db: Session = Depends(get_db), now: datetime = Depends(get_now)):
    tid = principal.tenant_id
    policy = _policy(db, tid)

    plans = {p.plan_key: p for p in db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == tid)).all()}

    if policy.first_call_at is not None:
        elapsed = max(0, int((now - _aware(policy.first_call_at)).total_seconds()))
        first_call = {"key": "first_call", "ok": True, "detail": f"First call received {elapsed}s ago"}
    else:
        first_call = {"key": "first_call", "ok": False, "detail": "Waiting for your first call…"}

    # Global: BillingEvent has no tenant_id; reflects Stripe events for the whole deployment (one Stripe account per deployment).
    last_event = db.scalar(select(func.max(BillingEvent.created_at)))
    webhook_age = None if last_event is None else max(0, int((now - _aware(last_event)).total_seconds()))
    webhooks_ok = webhook_age is not None and _aware(last_event) >= now - timedelta(hours=24)

    dead = db.scalar(select(func.count()).select_from(MeterBatch).where(
        MeterBatch.tenant_id == tid, MeterBatch.status == "dead")) or 0

    tenant = db.get(Tenant, tid)
    if tenant is not None and tenant.source != "seeded":
        stripe_check = (_cached_stripe_check(tid, gateway, missing=RECONNECT_KEY, rejected=RECONNECT_KEY)
                        if tenant.stripe_key_enc
                        else {"key": "stripe", "ok": False, "detail": "Connect your Stripe test key"})
        meter_check, plans_check = _plan_builder_checks(tenant, policy, plans)
    else:
        stripe_check = _cached_stripe_check(tid, gateway)
        meter_check, plans_check = _bootstrap_checks(policy, plans)
    checks = [
        stripe_check,
        meter_check,
        plans_check,
        first_call,
        {"key": "webhooks", "ok": webhooks_ok,
         "detail": f"Last Stripe event {webhook_age}s ago" if webhooks_ok
         else ("No Stripe events yet — run make webhooks" if webhook_age is None
               else f"Last Stripe event {webhook_age}s ago")},
        {"key": "meter_delivery", "ok": dead == 0,
         "detail": "All usage delivered to Stripe" if dead == 0
         else f"{dead} meter batches failed — check Stripe key"},
    ]
    ttfc = None
    if policy.first_call_at is not None:
        ttfc = int((_aware(policy.first_call_at) - _aware(policy.created_at)).total_seconds())
    return {
        "checks": checks,
        "mode": policy.enforcement_mode,
        "time_to_first_call_seconds": ttfc,
        "policy": {
            "floor_bps": policy.floor_bps, "notice_days": policy.notice_days,
            "default_cost_micros_per_min": policy.default_cost_micros_per_min,
            "min_basis_minutes": policy.min_basis_minutes,
        },
    }


@router.put("/api/v1/setup/mode")
def set_mode(body: ModeBody, principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db)):
    policy = _policy(db, principal.tenant_id)
    previous = policy.enforcement_mode
    policy.enforcement_mode = body.mode
    record_audit(db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                 action="policy.mode_changed", subject_type="margin_policy", subject_id=principal.tenant_id,
                 details={"from": previous, "to": body.mode})
    db.commit()
    return {"mode": policy.enforcement_mode}


@router.post("/api/v1/setup/checkout-link")
def checkout_link(body: CheckoutBody, principal: Principal = Depends(require_session),
                  db: Session = Depends(get_db), gateway: StripeGateway = Depends(get_gateway)):
    tid = principal.tenant_id
    if db.scalar(select(EndCustomer.id).where(EndCustomer.tenant_id == tid, EndCustomer.external_ref == body.external_ref)):
        raise HTTPException(status_code=409, detail="A customer with this external reference already exists")
    tenant = db.get(Tenant, tid)
    seeded = tenant is not None and tenant.source == "seeded"
    standard = db.get(PricingPlan, (tid, body.plan_key))
    if standard is not None and standard.collection_method == "send_invoice":
        raise HTTPException(status_code=409, detail="This plan bills by invoice. Use Add customer.")
    # The bootstrap rule (Standard needs its fee price) is the seeded demo's; a self-serve "Standard" may have no fee.
    bootstrap_standard = seeded and body.plan_key == "standard"
    if standard is None or not standard.stripe_metered_price_id or (
            bootstrap_standard and not standard.stripe_platform_price_id):
        raise HTTPException(status_code=409, detail="Standard plan is not synced — run make stripe-bootstrap"
                            if bootstrap_standard else "This plan is not synced to Stripe yet")
    if fee_price_missing(standard):
        raise HTTPException(status_code=409, detail=FEE_PRICE_MISSING)
    fee_ids = [standard.stripe_platform_price_id] if standard.stripe_platform_price_id else []
    country = body.country.upper()
    origin = settings.dashboard_origin.rstrip("/")
    metadata = {"tenant_id": tid, "external_ref": body.external_ref, "name": body.name, "country": country}
    if not seeded:  # seeded Aurva's metadata stays exactly as before
        metadata["plan_key"] = body.plan_key
    try:
        url = gateway.create_checkout_session(
            price_ids=[*fee_ids, standard.stripe_metered_price_id],
            metered_price_ids=[standard.stripe_metered_price_id],
            success_url=f"{origin}/dashboard?checkout=success",
            cancel_url=f"{origin}/dashboard/setup?checkout=cancelled",
            metadata=metadata,
        )
    except Exception:  # noqa: BLE001 - never leak Stripe error text
        log.warning("Checkout session creation failed", exc_info=True)
        raise HTTPException(status_code=502, detail="Stripe could not create the Checkout session")
    record_audit(db, tenant_id=tid, actor=principal.actor, actor_kind=principal.kind,
                 action="checkout.link_created", subject_type="checkout", subject_id=body.external_ref,
                 details={"external_ref": body.external_ref, "name": body.name, "country": country})
    db.commit()
    return {"url": url}


@router.post("/api/v1/setup/sync-stripe")
def sync_stripe(principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db),
                gateway: StripeGateway = Depends(get_gateway)):
    tid = principal.tenant_id
    plan_by_price: dict[str, str] = {}
    for p in db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == tid)).all():
        for price_id in [p.stripe_metered_price_id, *(e.get("metered_price_id") for e in p.previous_prices or [])]:
            if price_id:
                plan_by_price.setdefault(price_id, p.plan_key)
    if not plan_by_price:
        raise HTTPException(status_code=409, detail="Plans are not synced — run make stripe-bootstrap")
    try:
        subs = gateway.list_managed_subscriptions(price_ids=list(plan_by_price))
    except Exception:  # noqa: BLE001
        log.warning("Listing Stripe subscriptions failed", exc_info=True)
        raise HTTPException(status_code=502, detail="Stripe could not list subscriptions")
    # Global on purpose: stripe_customer_id / stripe_subscription_id are globally unique, so a Stripe customer
    # can belong to only one tenant; importing it into a second tenant would violate the constraint.
    known_subs = set(db.scalars(select(EndCustomer.stripe_subscription_id)).all())
    known_customers = set(db.scalars(select(EndCustomer.stripe_customer_id)).all())
    imported = 0
    for sub in subs:
        if sub.id in known_subs or sub.customer in known_customers:
            continue
        plan_key = next((plan_by_price[p] for p in sub.price_ids if p in plan_by_price), None)
        if plan_key is None:
            continue
        ec = EndCustomer(
            tenant_id=tid, external_ref=sub.customer, name=sub.customer, country=UNKNOWN_COUNTRY,
            plan_key=plan_key, stripe_customer_id=sub.customer, stripe_subscription_id=sub.id,
            stripe_clock_id=sub.test_clock, period_start=sub.period_start, period_end=sub.period_end)
        db.add(ec)
        db.flush()
        known_subs.add(sub.id)
        known_customers.add(sub.customer)
        record_audit(db, tenant_id=tid, actor=principal.actor, actor_kind=principal.kind,
                     action="customer.imported", subject_type="end_customer", subject_id=ec.id,
                     details={"stripe_customer_id": sub.customer, "stripe_subscription_id": sub.id,
                              "plan_key": plan_key})
        imported += 1
    db.commit()
    return {"imported": imported}
