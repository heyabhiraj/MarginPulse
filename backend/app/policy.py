"""Pure margin-floor (R1) and notice-period (R2) policy. No DB, Stripe or web imports."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.margin import CostBasis
from app.units import UnitSpec
from app.money import (
    MICROS_PER_CENT,
    Tier,
    apply_percent_off_cents,
    graduated_charge_cents,
    margin_bps,
    min_price_micros,
)

SECONDS_PER_DAY = 86_400


@dataclass(frozen=True)
class PlanTerms:
    plan_key: str
    platform_fee_cents: int
    tiers: tuple[Tier, ...]
    per: int = 1  # meter units per display unit the tiers are priced in


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: Literal["R1"]
    cost_micros_per_min: int
    min_price_micros_per_min: int
    price_micros_per_min: int
    margin_bps_after: int | None
    volume_minutes: int
    basis_source: str
    explanation: str


def revenue_after_cents(volume: int, plan: PlanTerms, percent_off: int) -> int:
    total = plan.platform_fee_cents + graduated_charge_cents(volume, plan.tiers, plan.per)
    return apply_percent_off_cents(total, percent_off)


def effective_price_micros(volume: int, plan: PlanTerms, percent_off: int = 0) -> int:
    return revenue_after_cents(volume, plan, percent_off) * MICROS_PER_CENT * plan.per // max(volume, 1)


def format_usd_per_min(micros: int) -> str:
    dollars = (Decimal(micros) / Decimal(1_000_000)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return f"${dollars}"


def format_usd_per_unit(micros: int, unit: UnitSpec | None) -> str:
    """Minutes keep the 3-decimal per-minute format; other units show exact dollars, at least 3 decimals."""
    if unit is None or unit.unit == "minutes":
        return format_usd_per_min(micros)
    text = f"{Decimal(micros) / Decimal(1_000_000):.6f}".rstrip("0")
    whole, _, frac = text.partition(".")
    return f"${whole}.{frac.ljust(3, '0')}"


def _format_floor(floor_bps: int) -> str:
    if floor_bps % 100 == 0:
        return str(floor_bps // 100)
    return str((Decimal(floor_bps) / Decimal(100)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def evaluate(
    *,
    customer_name: str,
    basis: CostBasis,
    plan: PlanTerms,
    percent_off: int,
    floor_bps: int,
    change: Literal["discount", "plan"],
    unit: UnitSpec | None = None,
) -> Decision:
    if not 0 <= percent_off <= 100:
        raise ValueError("percent_off must be between 0 and 100")
    volume = basis.minutes
    cost = basis.micros_per_min
    min_price = min_price_micros(cost, floor_bps)
    revenue = revenue_after_cents(volume, plan, percent_off)
    price = revenue * MICROS_PER_CENT * plan.per // max(volume, 1)
    allowed = price >= min_price
    minutes_unit = unit is None or unit.unit == "minutes"
    suffix = "/min" if minutes_unit else unit.price_suffix
    c, pmin, peff = (format_usd_per_unit(v, unit) for v in (cost, min_price, price))
    if allowed:
        text = f"Allowed. {customer_name} would pay {peff}{suffix}, above your minimum of {pmin}{suffix}."
    elif minutes_unit:
        text = (
            f"{customer_name}'s calls cost {c}/min over the last 30 days. "
            f"At your {_format_floor(floor_bps)}% floor the lowest price you can charge is {pmin}/min. "
            f"This {change} would charge {peff}/min."
        )
    else:
        text = (
            f"{customer_name}'s usage costs {c}{suffix} over the last 30 days. "
            f"At your {_format_floor(floor_bps)}% floor the lowest price you can charge is {pmin}{suffix}. "
            f"This {change} would charge {peff}{suffix}."
        )
    if basis.source == "default":
        if minutes_unit:
            text += (
                f" Not enough call history for {customer_name} ({basis.minutes} min). "
                f"Using your default cost of {c}/min."
            )
        else:
            text += (
                f" Not enough usage history for {customer_name} ({basis.minutes} {unit.plural}). "
                f"Using your default cost of {c}{suffix}."
            )
    return Decision(
        allowed=allowed,
        rule="R1",
        cost_micros_per_min=cost,
        min_price_micros_per_min=min_price,
        price_micros_per_min=price,
        margin_bps_after=margin_bps(revenue, cost * volume // plan.per),
        volume_minutes=volume,
        basis_source=basis.source,
        explanation=text,
    )


def add_months(ts: int, months: int) -> int:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    index = dt.year * 12 + (dt.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return int(dt.replace(year=year, month=month, day=day).timestamp())


def next_effective_period_start(*, period_end: int, now: int, notice_days: int) -> int:
    earliest = now + notice_days * SECONDS_PER_DAY
    k = 0
    candidate = period_end
    while candidate < earliest:
        k += 1
        candidate = add_months(period_end, k)
    return candidate


def notice_due(effective_at: int, notice_days: int) -> int:
    return effective_at - notice_days * SECONDS_PER_DAY
