from dataclasses import asdict
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import money
from app.clock import get_now
from app.database import get_db
from app.deals import deal_item
from app.deps import Principal, current_principal
from app.margin import MarginSnapshot, cost_basis, customer_snapshot
from app.models import Call, DealRequest, EndCustomer, MarginPolicy, PricingPlan

router = APIRouter()


def _iso(value: datetime) -> str:
    """UTC ISO-8601 with its offset; SQLite hands back naive datetimes, which are stored as UTC."""
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def _policy(db: Session, tenant_id: str) -> MarginPolicy:
    policy = db.get(MarginPolicy, tenant_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="Margin policy not configured")
    return policy


def _snapshot(db: Session, ec: EndCustomer, policy: MarginPolicy) -> MarginSnapshot:
    plan = db.get(PricingPlan, (ec.tenant_id, ec.plan_key))
    if plan is None:
        raise HTTPException(status_code=404, detail=f"Pricing plan {ec.plan_key} not found")
    return customer_snapshot(db, ec=ec, policy=policy, plan=plan)


@router.get("/api/v1/margin/customers")
def list_margin(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    tid = principal.tenant_id
    policy = _policy(db, tid)
    ecs = db.scalars(select(EndCustomer).where(EndCustomer.tenant_id == tid)).all()
    snaps = [_snapshot(db, ec, policy) for ec in ecs]
    snaps.sort(key=lambda s: (s.margin_bps is None or s.status == "no_usage", s.margin_bps or 0, s.name))
    revenue = sum(s.revenue_cents for s in snaps)
    cost = sum(s.cost_micros for s in snaps)
    names = {ec.id: ec.name for ec in ecs}
    latest = db.scalars(
        select(Call).where(Call.tenant_id == tid).order_by(Call.started_at.desc(), Call.id.desc()).limit(10)
    ).all()
    return {
        "customers": [asdict(s) for s in snaps],
        "totals": {
            "minutes": sum(s.minutes for s in snaps), "revenue_cents": revenue, "cost_micros": cost,
            "margin_bps": money.margin_bps(revenue, cost),
            "below_floor_count": sum(1 for s in snaps if s.status == "below_floor"),
        },
        "policy": {"floor_bps": policy.floor_bps, "enforcement_mode": policy.enforcement_mode},
        "period": {"start": min((e.period_start for e in ecs), default=None),
                   "end": max((e.period_end for e in ecs), default=None)},
        "latest_calls": [
            {"call_id": c.call_id, "customer": names.get(c.end_customer_id), "started_at": _iso(c.started_at),
             "billable_minutes": c.billable_minutes, "cost_total_micros": c.cost_total_micros}
            for c in latest
        ],
    }


@router.get("/api/v1/margin/customers/{customer_id}")
def margin_detail(customer_id: str, principal: Principal = Depends(current_principal),
                  db: Session = Depends(get_db), now: datetime = Depends(get_now)):
    ec = db.get(EndCustomer, customer_id)
    if ec is None or ec.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=404, detail="Customer not found")
    policy = _policy(db, ec.tenant_id)
    snap = _snapshot(db, ec, policy)
    basis = cost_basis(db, tenant_id=ec.tenant_id, end_customer_id=ec.id, now=now, policy=policy)
    calls = db.scalars(
        select(Call).where(Call.tenant_id == ec.tenant_id, Call.end_customer_id == ec.id)
        .order_by(Call.started_at.desc(), Call.id.desc()).limit(50)
    ).all()
    deals = db.scalars(
        select(DealRequest).where(DealRequest.tenant_id == ec.tenant_id, DealRequest.end_customer_id == ec.id)
        .order_by(DealRequest.created_at.desc())
    ).all()
    return {
        **asdict(snap),
        "stripe_customer_id": ec.stripe_customer_id,
        "policy": {"floor_bps": policy.floor_bps, "at_risk_band_bps": policy.at_risk_band_bps,
                   "enforcement_mode": policy.enforcement_mode},
        "basis": asdict(basis),
        "min_price_micros_per_min": money.min_price_micros(basis.micros_per_min, policy.floor_bps),
        "recent_calls": [
            {"call_id": c.call_id, "started_at": _iso(c.started_at), "duration_seconds": c.duration_seconds,
             "billable_minutes": c.billable_minutes, "cost_total_micros": c.cost_total_micros}
            for c in calls
        ],
        "deals": [deal_item(db, d, {ec.id: ec.name}) for d in deals],
    }


_PLAN_ORDER = {"standard": 0, "premium": 1}


def _plan_tiers(tiers_json: list) -> list[dict]:
    """Micros tiers. A whole-cent tier also keeps the legacy `unit_amount_cents` field (an API field is never
    renamed for seeded tenants; the dashboard reads cents until it moves to micros)."""
    items = money.tiers_to_json(money.tiers_from_json(tiers_json))
    for item in items:
        if item["unit_amount_micros"] % money.MICROS_PER_CENT == 0:
            item["unit_amount_cents"] = item["unit_amount_micros"] // money.MICROS_PER_CENT
    return items


@router.get("/api/v1/plans")
def list_plans(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    plans = db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == principal.tenant_id)).all()
    plans.sort(key=lambda p: (_PLAN_ORDER.get(p.plan_key, 2), p.plan_key))
    return {"plans": [
        {"plan_key": p.plan_key, "name": p.name, "platform_fee_cents": p.platform_fee_cents,
         "tiers": _plan_tiers(p.tiers_json)}
        for p in plans
    ]}
