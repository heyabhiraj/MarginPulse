"""Quotes (self-serve spec §9): a Stripe Quote for an applied discount or reprice.

The quote is a document for the customer. The change itself is applied by the schedule/coupon flow, never by the
quote being accepted.
"""

import logging

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.customers import FEE_PRICE_MISSING, fee_price_missing
from app.deps import Principal
from app.models import DealRequest, EndCustomer, PricingPlan
from app.money import tiers_from_json
from app.stripe_gateway import StripeGateway
from app.units import tenant_unit

log = logging.getLogger(__name__)
QUOTABLE = ("applied", "overridden")


def _dollars(micros: int) -> str:
    whole, frac = divmod(micros, 1_000_000)
    return f"${whole}.{f'{frac:06d}'.rstrip('0').ljust(2, '0')}"


def tier_line(plan: PricingPlan, unit) -> str:
    """Plain tier summary in the tenant's unit, e.g. "first 1,000,000 tokens $0.002/1K tokens, then $0.0015/1K tokens"."""
    parts, prev = [], 0
    for tier in tiers_from_json(plan.tiers_json):
        price = f"{_dollars(tier.unit_amount_micros)}{unit.price_suffix}"
        if tier.up_to is None:
            parts.append(f"{price}" if not parts else f"then {price}")
        else:
            parts.append(f"{'first' if not prev else 'next'} {tier.up_to - prev:,} {unit.plural} {price}")
            prev = tier.up_to
    return ", ".join(parts)


def _deal(db: Session, principal: Principal, deal_id: str) -> DealRequest:
    deal = db.get(DealRequest, deal_id)
    if deal is None or deal.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=404, detail="Deal not found")
    return deal


def create_deal_quote(db: Session, gateway: StripeGateway, *, principal: Principal, deal_id: str) -> DealRequest:
    deal = _deal(db, principal, deal_id)
    if deal.stripe_quote_id:
        return deal
    if deal.status not in QUOTABLE:
        raise HTTPException(status_code=409, detail="Only applied changes can be quoted.")
    ec = db.get(EndCustomer, deal.end_customer_id)
    plan_key = deal.params_json["plan_key"] if deal.kind == "reprice" else ec.plan_key
    plan = db.get(PricingPlan, (deal.tenant_id, plan_key))
    if plan is None or not plan.stripe_metered_price_id:
        raise HTTPException(status_code=409, detail="The plan has no Stripe prices yet.")
    if fee_price_missing(plan):
        raise HTTPException(status_code=409, detail=FEE_PRICE_MISSING)
    # A usage-only plan has no fee price: its quote carries just the metered price (and the coupon, if any).
    fee_ids = [plan.stripe_platform_price_id] if plan.stripe_platform_price_id else []
    coupon = deal.stripe_object_id if deal.kind == "discount" else None
    try:
        quote_id = gateway.create_quote(
            customer=ec.stripe_customer_id, price_ids=fee_ids,
            metered_price_ids=[plan.stripe_metered_price_id], coupon_id=coupon,
            description="Usage tiers: " + tier_line(plan, tenant_unit(db, deal.tenant_id)),
            idempotency_key=deal.id)
    except Exception:  # noqa: BLE001 - never leak Stripe error text
        db.rollback()
        log.warning("Creating a quote failed", exc_info=True)
        raise HTTPException(status_code=502, detail="Stripe could not create the quote")
    deal.stripe_quote_id = quote_id
    record_audit(db, tenant_id=deal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                 action="deal.quote_created", subject_type="deal", subject_id=deal.id,
                 details={"stripe_quote_id": quote_id})
    db.commit()
    return deal


def deal_quote_pdf(db: Session, gateway: StripeGateway, *, principal: Principal, deal_id: str) -> bytes:
    deal = _deal(db, principal, deal_id)
    if not deal.stripe_quote_id:
        raise HTTPException(status_code=409, detail="Create the quote first.")
    try:
        return gateway.quote_pdf(deal.stripe_quote_id)
    except Exception:  # noqa: BLE001
        log.warning("Fetching a quote PDF failed", exc_info=True)
        raise HTTPException(status_code=502, detail="Stripe could not return the quote PDF")
