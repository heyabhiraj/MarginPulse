"""Plan builder (self-serve spec §4): a company's usage plans, created in its own Stripe account.

Each plan is one Product (`mp_<tenant>_<plan key>`), an optional flat monthly fee Price and a graduated metered
Price on the company's one meter. Prices are looked up by versioned lookup keys and carry a fingerprint of what they
charge, so a retry after a Stripe failure reuses a price only when it charges exactly the same, never the old amount
of a changed body. Every Stripe call that creates something happens before any database write; the plan row, the
policy's meter id, the tenant's unit and the audit event are then committed together.

Editing creates new Prices (version + 1); the old ones are archived after the commit, best effort, so a failed edit
never archives the live version's prices. Archived prices keep billing existing subscriptions, and stay priceable
through `PricingPlan.previous_prices`.

Seeded tenants (Aurva) keep their catalog from `make stripe-bootstrap`; only self-serve companies use the builder.
"""

import hashlib
import logging
import re
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import money
from app.audit import record_audit
from app.chain import canonical_json
from app.deps import Principal
from app.models import MarginPolicy, PricingPlan, Tenant
from app.money import MICROS_PER_USD, Tier, stripe_unit_amount_decimal, tiers_from_json, tiers_to_json
from app.stripe_gateway import StripeGateway, is_stripe_error
from app.units import UnitSpec, meter_event_name, unit_spec

log = logging.getLogger(__name__)

MAX_PLANS = 3
DEFAULT_DAYS_UNTIL_DUE = 30
PLAN_KEY_MAX = 30

SEEDED = "Seeded workspaces manage plans with make stripe-bootstrap."
CHOOSE_UNIT = "Choose a unit for your first plan."
TOO_MANY = f"A company can have at most {MAX_PLANS} plans."
TIERS_RULE = "Tiers must rise and end with an unlimited tier."
STRIPE_FAILED = "Stripe could not save this plan."
NOT_FOUND = "Plan not found"

_PLAN_ORDER = {"standard": 0, "premium": 1}


class TierIn(BaseModel):
    up_to_display: int | None = Field(gt=0)  # in display units, which equal meter units for every unit; None = unlimited
    unit_amount_micros: int = Field(ge=0, le=10_000 * MICROS_PER_USD)  # per display unit (per 1K tokens for tokens)


class CollectionIn(BaseModel):
    method: Literal["charge_automatically", "send_invoice"] = "charge_automatically"
    days_until_due: int | None = Field(None, ge=1, le=90)  # send_invoice only; defaults to 30


class PlanIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    platform_fee_cents: int = Field(ge=0, le=10_000_000)
    tiers: list[TierIn] = Field(min_length=1, max_length=5)
    collection: CollectionIn = Field(default_factory=CollectionIn)
    unit: Literal["minutes", "tokens", "requests", "custom"] | None = None
    unit_label: str | None = Field(None, min_length=1, max_length=30, pattern=r"^[a-z][a-z ]*$")
    billing_basis: Literal["flat", "cost_weighted"] = "flat"
    target_margin_pct: int | None = Field(None, ge=5, le=90)

    @model_validator(mode="after")
    def _weighted_needs_target(self):
        if self.billing_basis == "cost_weighted" and self.target_margin_pct is None:
            raise ValueError("target_margin_pct is required for cost-weighted billing")
        return self


def plan_key_for(name: str) -> str:
    """Slug of the plan name: lowercase `[a-z0-9_]`, at most 30 chars ("Pro Plus!" → "pro_plus")."""
    key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:PLAN_KEY_MAX].strip("_")
    return key or "plan"


def _stripe_tid(tenant_id: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", tenant_id)


def product_id_for(tenant_id: str, plan_key: str) -> str:
    return f"mp_{_stripe_tid(tenant_id)}_{plan_key}"


def _lookup_key(tenant_id: str, plan_key: str, kind: Literal["fee", "usage"], version: int) -> str:
    return f"mp_{_stripe_tid(tenant_id)}_{plan_key}_{kind}_v{version}"


def price_fingerprint(spec: dict) -> str:
    """16 hex chars of sha256 over the canonical JSON of everything that defines a price (amounts, tiers, meter,
    interval, product). A price whose fingerprint differs is never reused for a lookup key."""
    return hashlib.sha256(canonical_json(spec).encode()).hexdigest()[:16]


# --- validation ---------------------------------------------------------------------------------------------

def require_self_serve(db: Session, tenant_id: str) -> Tenant:
    """The tenant row of a self-serve company; seeded tenants (or no row) answer 409."""
    tenant = db.get(Tenant, tenant_id)
    if tenant is None or tenant.source == "seeded":
        raise HTTPException(status_code=409, detail=SEEDED)
    return tenant


def _check_tiers(tiers: list[TierIn]) -> None:
    """Finite `up_to` values strictly rise and only the last tier is unlimited."""
    *finite, last = [t.up_to_display for t in tiers]
    if last is not None or any(u is None for u in finite) or any(b <= a for a, b in zip(finite, finite[1:])):
        raise HTTPException(status_code=422, detail=TIERS_RULE)


def _resolve_unit(tenant: Tenant, body: PlanIn) -> tuple[str, str | None]:
    """(unit, label) for this plan. The first plan picks the unit; later plans may omit it but never change it."""
    if tenant.usage_unit is None:
        if body.unit is None:
            raise HTTPException(status_code=422, detail=CHOOSE_UNIT)
        label = " ".join(body.unit_label.split()) if body.unit == "custom" and body.unit_label else None
        return body.unit, label
    current = unit_spec(tenant.usage_unit, tenant.unit_label)
    if body.unit is not None:
        asked = unit_spec(body.unit, body.unit_label if body.unit_label else tenant.unit_label)
        if (asked.unit, asked.singular) != (current.unit, current.singular):
            raise HTTPException(status_code=409, detail=f"Your unit is already {current.plural}.")
    return tenant.usage_unit, tenant.unit_label


def _collection(body: CollectionIn) -> tuple[str, int | None]:
    if body.method == "send_invoice":
        return body.method, body.days_until_due or DEFAULT_DAYS_UNTIL_DUE
    return body.method, None


# --- Stripe -------------------------------------------------------------------------------------------------

def _fingerprinted(spec: dict) -> dict:
    return {**spec, "fingerprint": price_fingerprint(spec)}


def _sync_stripe(gateway: StripeGateway, *, tenant: Tenant, unit: UnitSpec, plan_key: str, body: PlanIn,
                 version: int) -> dict:
    """Meter, Product, fee and metered Prices for one plan version. No database access.

    Prices carry a fingerprint of their spec, so a retry reuses a price only when it charges exactly this."""
    event_name = meter_event_name(tenant)
    meter_id = gateway.ensure_meter(event_name=event_name, display_name=f"MarginPulse {unit.plural}")
    product_id = gateway.ensure_product(product_id=product_id_for(tenant.id, plan_key), name=body.name)
    fee_price = None
    if body.platform_fee_cents > 0:
        fee_price = gateway.ensure_price(
            lookup_key=_lookup_key(tenant.id, plan_key, "fee", version), product_name=body.name,
            spec=_fingerprinted({"type": "licensed", "unit_amount": body.platform_fee_cents, "interval": "month",
                                 "product": product_id}))
    stripe_tiers = [{"up_to": t.up_to_display,
                     "unit_amount_decimal": stripe_unit_amount_decimal(t.unit_amount_micros, unit.per)}
                    for t in body.tiers]
    metered_price = gateway.ensure_price(
        lookup_key=_lookup_key(tenant.id, plan_key, "usage", version), product_name=body.name,
        spec=_fingerprinted({"type": "metered", "meter_event_name": event_name, "tiers": stripe_tiers,
                             "interval": "month", "product": product_id}))
    return {"meter_id": meter_id, "product_id": product_id, "fee_price": fee_price, "metered_price": metered_price}


def _sync_or_502(gateway: StripeGateway, *, tenant: Tenant, plan_key: str, **kwargs) -> dict:
    """`_sync_stripe`, with any failure answered as 502 (nothing has been written to the database yet).

    A Stripe error is logged by type only (its text can echo request data); anything else is a bug and is logged
    with its traceback."""
    try:
        return _sync_stripe(gateway, tenant=tenant, plan_key=plan_key, **kwargs)
    except Exception as exc:  # noqa: BLE001 - the answer never echoes the error text
        log.warning("Stripe could not save plan %s of tenant %s (%s)", plan_key, tenant.id, type(exc).__name__,
                    exc_info=None if is_stripe_error(exc) else exc)
        raise HTTPException(status_code=502, detail=STRIPE_FAILED) from None


def _archive_after_commit(gateway: StripeGateway, *, tenant_id: str, plan_key: str, price_ids: list[str]) -> None:
    """Archive the replaced version's prices once the new version is committed. Best effort: a price left active
    is harmless (nothing new uses it), while archiving before the commit could strand the live version."""
    for price_id in price_ids:
        try:
            gateway.archive_price(price_id)
        except Exception as exc:  # noqa: BLE001 - logged by type only, never the error text
            log.warning("Old price %s of plan %s (tenant %s) could not be archived (%s)", price_id, plan_key,
                        tenant_id, type(exc).__name__)


def _apply(db: Session, plan: PricingPlan, tenant: Tenant, *, unit: str, label: str | None, body: PlanIn,
           version: int, synced: dict) -> None:
    method, days = _collection(body.collection)
    plan.name = body.name
    plan.platform_fee_cents = body.platform_fee_cents
    plan.tiers_json = tiers_to_json([Tier(t.up_to_display, t.unit_amount_micros) for t in body.tiers])
    plan.collection_method, plan.days_until_due = method, days
    plan.stripe_product_id = synced["product_id"]
    plan.stripe_platform_price_id = synced["fee_price"]
    plan.stripe_metered_price_id = synced["metered_price"]
    plan.version = version
    plan.billing_basis = body.billing_basis
    plan.target_margin_bps = body.target_margin_pct * 100 if body.billing_basis == "cost_weighted" else None
    policy = db.get(MarginPolicy, tenant.id)
    if policy is None:  # registration creates one; keep the new-company defaults if it is somehow missing
        policy = MarginPolicy(tenant_id=tenant.id, enforcement_mode="shadow", floor_bps=2500, at_risk_band_bps=500,
                              notice_days=14)
        db.add(policy)
    policy.stripe_meter_id = synced["meter_id"]
    tenant.usage_unit, tenant.unit_label = unit, label


def _commit(db: Session, *, principal: Principal, action: str, plan: PricingPlan) -> PricingPlan:
    record_audit(db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                 action=action, subject_type="pricing_plan", subject_id=plan.plan_key,
                 details={"plan_key": plan.plan_key, "version": plan.version,
                          "metered_price_id": plan.stripe_metered_price_id})
    try:
        db.commit()
    except IntegrityError:  # a concurrent create of the same key won
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A plan named {plan.name} already exists.") from None
    return plan


# --- create / update ----------------------------------------------------------------------------------------

def create_plan(db: Session, gateway: StripeGateway, *, principal: Principal, body: PlanIn) -> PricingPlan:
    tid = principal.tenant_id
    tenant = require_self_serve(db, tid)
    _check_tiers(body.tiers)
    unit, label = _resolve_unit(tenant, body)
    plans = db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == tid)).all()
    plan_key = plan_key_for(body.name)
    existing = next((p for p in plans if p.plan_key == plan_key), None)
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"A plan named {existing.name} already exists.")
    if len(plans) >= MAX_PLANS:
        raise HTTPException(status_code=409, detail=TOO_MANY)

    synced = _sync_or_502(gateway, tenant=tenant, plan_key=plan_key, unit=unit_spec(unit, label), body=body,
                          version=1)
    plan = PricingPlan(tenant_id=tid, plan_key=plan_key)
    db.add(plan)
    _apply(db, plan, tenant, unit=unit, label=label, body=body, version=1, synced=synced)
    return _commit(db, principal=principal, action="plan.created", plan=plan)


def update_plan(db: Session, gateway: StripeGateway, *, principal: Principal, plan_key: str,
                body: PlanIn) -> PricingPlan:
    tid = principal.tenant_id
    tenant = require_self_serve(db, tid)
    plan = db.get(PricingPlan, (tid, plan_key))
    if plan is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    _check_tiers(body.tiers)
    unit, label = _resolve_unit(tenant, body)

    version = plan.version + 1
    old = [p for p in (plan.stripe_platform_price_id, plan.stripe_metered_price_id) if p]
    synced = _sync_or_502(gateway, tenant=tenant, plan_key=plan_key, unit=unit_spec(unit, label), body=body,
                          version=version)
    previous = {"version": plan.version, "metered_price_id": plan.stripe_metered_price_id,
                "platform_price_id": plan.stripe_platform_price_id, "tiers": plan.tiers_json,
                "platform_fee_cents": plan.platform_fee_cents}
    plan.previous_prices = [*(plan.previous_prices or []), previous]  # a new list, so the JSON change is saved
    _apply(db, plan, tenant, unit=unit, label=label, body=body, version=version, synced=synced)
    _commit(db, principal=principal, action="plan.updated", plan=plan)
    _archive_after_commit(gateway, tenant_id=tid, plan_key=plan_key, price_ids=old)
    return plan


# --- read ---------------------------------------------------------------------------------------------------

def _plan_tiers(tiers_json: list) -> list[dict]:
    """Micros tiers. A whole-cent tier also keeps the legacy `unit_amount_cents` field (an API field is never
    renamed for seeded tenants; the dashboard reads cents until it moves to micros)."""
    items = tiers_to_json(tiers_from_json(tiers_json))
    for item in items:
        if item["unit_amount_micros"] % money.MICROS_PER_CENT == 0:
            item["unit_amount_cents"] = item["unit_amount_micros"] // money.MICROS_PER_CENT
    return items


def plan_item(plan: PricingPlan) -> dict:
    return {
        "plan_key": plan.plan_key, "name": plan.name, "version": plan.version,
        "platform_fee_cents": plan.platform_fee_cents, "tiers": _plan_tiers(plan.tiers_json),
        "collection": {"method": plan.collection_method, "days_until_due": plan.days_until_due},
        "billing_basis": plan.billing_basis,
        "target_margin_pct": plan.target_margin_bps // 100 if plan.target_margin_bps else None,
        "stripe": {"product_id": plan.stripe_product_id, "platform_price_id": plan.stripe_platform_price_id,
                   "metered_price_id": plan.stripe_metered_price_id},
    }


def plans_payload(db: Session, tenant_id: str) -> dict:
    """The tenant's unit (minutes until one is picked) and its plans: standard, premium, then by key."""
    tenant = db.get(Tenant, tenant_id)
    unit = unit_spec(tenant.usage_unit, tenant.unit_label) if tenant else unit_spec(None)
    plans = list(db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == tenant_id)).all())
    plans.sort(key=lambda p: (_PLAN_ORDER.get(p.plan_key, 2), p.plan_key))
    return {
        "unit": unit.unit,
        "unit_label": tenant.unit_label if tenant and unit.unit == "custom" else None,
        "per": unit.per,
        "price_suffix": unit.price_suffix,
        "plans": [plan_item(p) for p in plans],
    }
