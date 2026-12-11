"""Deal Desk service: margin floor (R1), notice period (R2) and two-person override (R3).

Domain failures are raised as HTTPException so every caller (REST, later MCP) shares the same mapping.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import policy
from app.config import settings
from app.audit import record_audit
from app.customers import FEE_PRICE_MISSING, fee_price_missing
from app.deps import Principal
from app.margin import cost_basis
from app.models import DealRequest, EndCustomer, MarginPolicy, PricingPlan
from app.money import tiers_from_json
from app.stripe_gateway import StripeGateway
from app.units import tenant_unit

Kind = Literal["discount", "reprice"]
OVERRIDE_REQUESTED_BY = "override_requested_by"  # kept in decision_json, next to last_error


def _to_dt(value: int) -> datetime:
    return datetime.fromtimestamp(value, timezone.utc)


def _to_ts(value: datetime | None) -> int | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def _customer(db: Session, tenant_id: str, end_customer_id: str) -> EndCustomer:
    ec = db.get(EndCustomer, end_customer_id)
    if ec is None or ec.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Customer not found")
    return ec


def _policy(db: Session, tenant_id: str) -> MarginPolicy:
    row = db.get(MarginPolicy, tenant_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Margin policy not configured")
    return row


def _plan_row(db: Session, tenant_id: str, plan_key: str) -> PricingPlan | None:
    return db.get(PricingPlan, (tenant_id, plan_key))


def _terms(row: PricingPlan, per: int = 1) -> policy.PlanTerms:
    return policy.PlanTerms(plan_key=row.plan_key, platform_fee_cents=row.platform_fee_cents,
                            tiers=tiers_from_json(row.tiers_json), per=per)


def _validate(db: Session, ec: EndCustomer, *, kind: str, percent_off: int | None, plan_key: str | None) -> PricingPlan:
    """Validate request fields; return the plan row to evaluate against."""
    if kind == "discount":
        if not isinstance(percent_off, int) or isinstance(percent_off, bool) or not 1 <= percent_off <= 100:
            raise HTTPException(status_code=422, detail="percent_off must be an integer between 1 and 100")
        row = _plan_row(db, ec.tenant_id, ec.plan_key)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Pricing plan {ec.plan_key} not found")
        return row
    if kind == "reprice":
        if not plan_key:
            raise HTTPException(status_code=422, detail="plan_key is required for a reprice")
        row = _plan_row(db, ec.tenant_id, plan_key)
        if row is None:
            raise HTTPException(status_code=422, detail="Unknown plan_key")
        if plan_key == ec.plan_key:
            raise HTTPException(status_code=422, detail="Customer is already on this plan")
        if fee_price_missing(row):  # only existing prices reach the schedule: never drop a fee silently
            raise HTTPException(status_code=409, detail=FEE_PRICE_MISSING)
        return row
    raise HTTPException(status_code=422, detail="kind must be 'discount' or 'reprice'")


def _decide(db: Session, ec: EndCustomer, pol: MarginPolicy, plan_row: PricingPlan, *, kind: str,
            percent_off: int | None, now: datetime) -> policy.Decision:
    unit = tenant_unit(db, ec.tenant_id)
    basis = cost_basis(db, tenant_id=ec.tenant_id, end_customer_id=ec.id, now=now, policy=pol, per=unit.per)
    return policy.evaluate(
        customer_name=ec.name, basis=basis, plan=_terms(plan_row, unit.per), unit=unit,
        percent_off=percent_off if kind == "discount" else 0, floor_bps=pol.floor_bps,
        change="discount" if kind == "discount" else "plan")


def evaluate_request(db: Session, *, tenant_id: str, end_customer_id: str, kind: Kind,
                     percent_off: int | None, plan_key: str | None, now: datetime) -> policy.Decision:
    """Pure read: evaluate a prospective change without writing anything."""
    ec = _customer(db, tenant_id, end_customer_id)
    plan_row = _validate(db, ec, kind=kind, percent_off=percent_off, plan_key=plan_key)
    return _decide(db, ec, _policy(db, tenant_id), plan_row, kind=kind, percent_off=percent_off, now=now)


def _audit(db: Session, principal: Principal, deal: DealRequest, action: str, **extra) -> None:
    decision = deal.decision_json or {}
    details = {"kind": deal.kind, "params": deal.params_json, "status": deal.status,
               "allowed": decision.get("allowed"), "explanation": decision.get("explanation"),
               "approver": deal.approver, "stripe_object_id": deal.stripe_object_id, **extra}
    if deal.effective_at is not None:  # R2: when the reprice takes effect and when the customer must be told
        details.update(effective_at=_to_ts(deal.effective_at), notice_due_at=_to_ts(deal.notice_due_at))
    record_audit(db, tenant_id=deal.tenant_id, actor=principal.actor, actor_kind=principal.kind, action=action,
                 subject_type="deal", subject_id=deal.id, details=details)


def _fail(db: Session, principal: Principal, deal: DealRequest, exc: Exception) -> None:
    """Record a failed application. The write-ahead `applying` row is already committed, so roll back only
    uncommitted noise and keep the Stripe object id (if a coupon was already created) for traceability."""
    coupon_id = deal.stripe_object_id
    db.rollback()
    deal.status = "failed"
    if coupon_id:
        deal.stripe_object_id = coupon_id
    deal.decision_json = {**(deal.decision_json or {}), "last_error": str(exc)}
    db.add(deal)
    _audit(db, principal, deal, "deal.failed", error=str(exc))
    db.commit()
    raise HTTPException(status_code=502, detail="Stripe rejected the change") from exc


def _apply_discount(db: Session, gateway: StripeGateway, ec: EndCustomer, deal: DealRequest, *, duration: str) -> None:
    pct = deal.params_json["percent_off"]
    coupon_id = gateway.create_coupon(percent_off=pct, duration=duration, name=f"{pct}% off — {ec.name}",
                                      idempotency_key=deal.id)
    deal.stripe_object_id = coupon_id  # recorded before apply_coupon so a failure leaves the coupon traceable
    gateway.apply_coupon(subscription_id=ec.stripe_subscription_id, coupon_id=coupon_id)


def _apply_reprice(db: Session, gateway: StripeGateway, ec: EndCustomer, pol: MarginPolicy, deal: DealRequest) -> None:
    new_plan = _plan_row(db, ec.tenant_id, deal.params_json["plan_key"])
    effective = _to_ts(deal.effective_at)
    if effective is None:
        now = gateway.customer_now(ec.stripe_customer_id)
        effective = policy.next_effective_period_start(period_end=ec.period_end, now=now, notice_days=pol.notice_days)
        deal.effective_at = _to_dt(effective)
        deal.notice_due_at = _to_dt(policy.notice_due(effective, pol.notice_days))
        db.commit()  # keep the chosen effective date stable across retries
    deal.stripe_object_id = gateway.schedule_plan_change(
        subscription_id=ec.stripe_subscription_id,
        new_price_ids=[p for p in (new_plan.stripe_platform_price_id, new_plan.stripe_metered_price_id) if p],
        effective_at=effective, idempotency_key=deal.id)


def _execute(db: Session, gateway: StripeGateway, principal: Principal, deal: DealRequest, *,
             final_status: str, action: str, duration: str | None = None) -> None:
    """Run the Stripe side of a deal already committed as `applying`; finalise or mark failed."""
    ec = _customer(db, deal.tenant_id, deal.end_customer_id)
    try:
        if deal.kind == "discount":
            _apply_discount(db, gateway, ec, deal, duration=duration or deal.params_json["duration"])
        else:
            _apply_reprice(db, gateway, ec, _policy(db, deal.tenant_id), deal)
    except Exception as exc:
        _fail(db, principal, deal, exc)
    deal.status = final_status
    if deal.decision_json and "last_error" in deal.decision_json:
        deal.decision_json = {k: v for k, v in deal.decision_json.items() if k != "last_error"}
    _audit(db, principal, deal, action)
    db.commit()


def submit_request(db: Session, gateway: StripeGateway, *, principal: Principal, end_customer_id: str, kind: Kind,
                   percent_off: int | None, duration: Literal["once", "forever"] | None, plan_key: str | None,
                   requester_kind: Literal["user", "api", "agent"], now: datetime) -> DealRequest:
    ec = _customer(db, principal.tenant_id, end_customer_id)
    plan_row = _validate(db, ec, kind=kind, percent_off=percent_off, plan_key=plan_key)
    if kind == "discount" and duration not in ("once", "forever"):
        raise HTTPException(status_code=422, detail="duration must be 'once' or 'forever'")
    pol = _policy(db, ec.tenant_id)
    decision = _decide(db, ec, pol, plan_row, kind=kind, percent_off=percent_off, now=now)
    params = {"percent_off": percent_off, "duration": duration} if kind == "discount" else {"plan_key": plan_key}
    deal = DealRequest(
        tenant_id=ec.tenant_id, end_customer_id=ec.id, kind=kind, params_json=params,
        requested_by=principal.actor, requester_kind=requester_kind, status="pending",
        decision_json=dataclasses.asdict(decision))
    blocked = not decision.allowed
    if blocked and pol.enforcement_mode == "enforce":
        deal.status = "blocked"
        db.add(deal)
        db.flush()
        _audit(db, principal, deal, "deal.blocked")
        db.commit()
        return deal
    deal.status = "applying"  # write-ahead: committed before any Stripe call
    db.add(deal)
    db.commit()
    _execute(db, gateway, principal, deal, final_status="would_block" if blocked else "applied",
             action="deal.would_block" if blocked else "deal.applied")
    return deal


def _get_deal(db: Session, tenant_id: str, deal_id: str, *, lock: bool = False) -> DealRequest:
    stmt = select(DealRequest).where(DealRequest.id == deal_id, DealRequest.tenant_id == tenant_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    deal = db.scalars(stmt).first()
    if deal is None:
        raise HTTPException(status_code=404, detail="Deal not found")
    return deal


def request_override(db: Session, *, principal: Principal, deal_id: str) -> DealRequest:
    deal = _get_deal(db, principal.tenant_id, deal_id)
    if deal.kind != "discount" or deal.status != "blocked":
        raise HTTPException(status_code=409, detail="Only blocked discounts can be overridden")
    deal.status = "override_pending"
    # R3 needs a second person: remember who asked, since `requested_by` may be an API key or the MCP agent.
    deal.decision_json = {**(deal.decision_json or {}), OVERRIDE_REQUESTED_BY: principal.actor}
    _audit(db, principal, deal, "deal.override_requested")
    db.commit()
    return deal


def approve_override(db: Session, gateway: StripeGateway, *, principal: Principal, deal_id: str,
                     reason: str) -> DealRequest:
    deal = _get_deal(db, principal.tenant_id, deal_id, lock=True)
    if principal.actor in (deal.requested_by, (deal.decision_json or {}).get(OVERRIDE_REQUESTED_BY)):
        db.rollback()
        raise HTTPException(status_code=403, detail="Another finance admin must approve this.")
    reason = reason.strip()
    if len(reason) < 10:
        db.rollback()
        raise HTTPException(status_code=422, detail="Reason must be at least 10 characters")
    if deal.kind != "discount" or deal.status != "override_pending":
        db.rollback()
        raise HTTPException(status_code=409, detail="Deal is not awaiting override approval")
    deal.approver = principal.actor
    deal.override_reason = reason
    deal.status = "applying"
    db.commit()  # write-ahead (releases the row lock); a second approver now sees `applying` and gets 409
    _execute(db, gateway, principal, deal, final_status="overridden", action="deal.overridden", duration="once")
    return deal


def retry_deal(db: Session, gateway: StripeGateway, *, principal: Principal, deal_id: str) -> DealRequest:
    deal = _get_deal(db, principal.tenant_id, deal_id, lock=True)
    if deal.status not in ("failed", "applying"):
        db.rollback()
        raise HTTPException(status_code=409, detail="Only failed or interrupted changes can be retried")
    override = deal.approver is not None
    if override and principal.role != "finance_admin":
        db.rollback()
        raise HTTPException(status_code=403, detail="Only finance admins can do this")
    deal.status = "applying"
    _audit(db, principal, deal, "deal.retried")
    db.commit()
    if override:
        _execute(db, gateway, principal, deal, final_status="overridden", action="deal.overridden", duration="once")
    else:
        blocked = not (deal.decision_json or {}).get("allowed", True)
        _execute(db, gateway, principal, deal, final_status="would_block" if blocked else "applied",
                 action="deal.would_block" if blocked else "deal.applied")
    return deal


def deal_item(db: Session, deal: DealRequest, names: dict[str, str] | None = None) -> dict:
    name = names.get(deal.end_customer_id) if names is not None else None
    if name is None:
        ec = db.get(EndCustomer, deal.end_customer_id)
        name = ec.name if ec else None
    created = deal.created_at if deal.created_at.tzinfo else deal.created_at.replace(tzinfo=timezone.utc)
    return {
        "id": deal.id, "end_customer_id": deal.end_customer_id, "customer": name, "kind": deal.kind,
        "params": deal.params_json, "status": deal.status, "requested_by": deal.requested_by,
        "requester_kind": deal.requester_kind, "decision": deal.decision_json, "approver": deal.approver,
        "override_reason": deal.override_reason, "stripe_object_id": deal.stripe_object_id,
        **({"stripe_quote_id": deal.stripe_quote_id,
            "quote_pdf_url": f"/api/v1/deals/{deal.id}/quote/pdf" if deal.stripe_quote_id else None}
           if settings.feature_quotes else {}),
        "last_error": (deal.decision_json or {}).get("last_error"),
        "effective_at": _to_ts(deal.effective_at), "notice_due_at": _to_ts(deal.notice_due_at),
        "created_at": created.isoformat(),
    }
