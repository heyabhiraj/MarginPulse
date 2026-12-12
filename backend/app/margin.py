"""Margin read models: per-customer revenue, cost, margin and status."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import money
from app.models import Call, DealRequest, EndCustomer, MarginPolicy, PricingPlan
from app.units import UnitSpec


@dataclass(frozen=True)
class CostBasis:
    micros_per_min: int
    minutes: int
    source: Literal["trailing_30d", "default"]


@dataclass
class MarginSnapshot:
    end_customer_id: str
    external_ref: str
    name: str
    country: str
    plan_key: str
    minutes: int
    revenue_cents: int
    cost_micros: int
    price_micros_per_min: int | None
    cost_micros_per_min: int | None
    margin_bps: int | None
    status: Literal["healthy", "at_risk", "below_floor", "no_usage"]
    cost_mix_micros_per_min: dict[str, int]


def status_for(margin_bps: int | None, policy: MarginPolicy) -> str:
    if margin_bps is None:
        return "no_usage"
    if margin_bps < policy.floor_bps:
        return "below_floor"
    if margin_bps < policy.floor_bps + policy.at_risk_band_bps:
        return "at_risk"
    return "healthy"


def cost_basis(db: Session, *, tenant_id: str, end_customer_id: str, now: datetime,
               policy: MarginPolicy, per: int = 1) -> CostBasis:
    """Trailing-30-day cost per display unit (`per` meter units); field names keep their legacy `_per_min`."""
    minutes, cost = db.execute(
        select(func.coalesce(func.sum(Call.billable_minutes), 0), func.coalesce(func.sum(Call.cost_total_micros), 0))
        .where(Call.tenant_id == tenant_id, Call.end_customer_id == end_customer_id,
               Call.started_at >= now - timedelta(days=30))
    ).one()
    minutes, cost = int(minutes), int(cost)
    if minutes >= policy.min_basis_minutes and minutes > 0:
        return CostBasis(cost * per // minutes, minutes, "trailing_30d")
    return CostBasis(policy.default_cost_micros_per_min, minutes, "default")


def previous_window(ec: EndCustomer) -> tuple[int, int]:
    """The billing period right before the customer's current one: same length, ending where it starts."""
    return ec.period_start - (ec.period_end - ec.period_start), ec.period_start


def customer_snapshot(db: Session, *, ec: EndCustomer, policy: MarginPolicy, plan: PricingPlan,
                      unit: UnitSpec | None = None, window: tuple[int, int] | None = None) -> MarginSnapshot:
    """`window` (unix start, end) views another period than the current one; calls are bounded to [start, end)."""
    per = unit.per if unit is not None else 1
    start = datetime.fromtimestamp(window[0] if window else ec.period_start, timezone.utc)
    end_bound = (Call.started_at < datetime.fromtimestamp(window[1], timezone.utc),) if window else ()
    minutes, stt, llm, tts, tel, total = (int(v) for v in db.execute(
        select(
            func.coalesce(func.sum(Call.billable_minutes), 0),
            func.coalesce(func.sum(Call.cost_stt_micros), 0),
            func.coalesce(func.sum(Call.cost_llm_micros), 0),
            func.coalesce(func.sum(Call.cost_tts_micros), 0),
            func.coalesce(func.sum(Call.cost_telephony_micros), 0),
            func.coalesce(func.sum(Call.cost_total_micros), 0),
        ).where(Call.tenant_id == ec.tenant_id, Call.end_customer_id == ec.id, Call.started_at >= start,
                Call.costs_json.is_(None), *end_bound)
    ).one())
    in_period = (Call.tenant_id == ec.tenant_id, Call.end_customer_id == ec.id, Call.started_at >= start, *end_bound)
    q_all, t_all = db.execute(select(func.coalesce(func.sum(Call.billable_minutes), 0),
                                     func.coalesce(func.sum(Call.cost_total_micros), 0)).where(*in_period)).one()
    voice_rows = int(minutes)
    minutes, total = int(q_all), int(t_all)
    component_totals: dict[str, int] = {}
    for (costs,) in db.execute(select(Call.costs_json).where(*in_period, Call.costs_json.is_not(None))):
        for name, micros in costs.items():
            component_totals[name] = component_totals.get(name, 0) + int(micros)
    revenue = plan.platform_fee_cents + money.graduated_charge_cents(
        minutes, money.tiers_from_json(plan.tiers_json), per)
    deal = db.scalars(
        select(DealRequest)
        .where(DealRequest.tenant_id == ec.tenant_id, DealRequest.end_customer_id == ec.id,
               DealRequest.kind == "discount", DealRequest.status == "applied")
        .order_by(DealRequest.created_at.desc())
    ).all()
    forever = next((d for d in deal if (d.params_json or {}).get("duration") == "forever"), None)
    if forever is not None and db.scalar(
        select(DealRequest.id)
        .where(DealRequest.tenant_id == ec.tenant_id, DealRequest.end_customer_id == ec.id,
               DealRequest.kind == "reprice", DealRequest.status == "applied",
               DealRequest.effective_at <= start, DealRequest.created_at > forever.created_at)
        .limit(1)
    ) is not None:
        forever = None  # R-30: the reprice phase was built without this discount
    if forever is not None:
        revenue = money.apply_percent_off_cents(revenue, int(forever.params_json["percent_off"]))
    if minutes == 0:
        status, margin = "no_usage", None
        price = cost_pm = None
    else:
        margin = money.margin_bps(revenue, total)
        status = status_for(margin, policy)
        price, cost_pm = revenue * 10_000 * per // minutes, total * per // minutes
    div = minutes or 1
    mix: dict[str, int] = {}
    if voice_rows or not component_totals:  # voice columns (always for seeded tenants, even with no calls yet)
        mix = {"stt": stt * per // div, "llm": llm * per // div, "tts": tts * per // div,
               "telephony": tel * per // div}
    for name, micros in component_totals.items():
        mix[name] = mix.get(name, 0) + micros * per // div
    return MarginSnapshot(
        end_customer_id=ec.id, external_ref=ec.external_ref, name=ec.name, country=ec.country,
        plan_key=ec.plan_key, minutes=minutes, revenue_cents=revenue, cost_micros=total,
        price_micros_per_min=price, cost_micros_per_min=cost_pm, margin_bps=margin, status=status,
        cost_mix_micros_per_min=mix,
    )
