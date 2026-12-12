"""Integer money helpers.

Conventions (never use float arithmetic for money):
- prices and revenue are integer cents
- vendor costs are integer micros (1 USD = 1,000,000 micros)
- tier prices are integer micros per display unit (per minute, per 1,000 tokens, per request, per custom unit);
  `per` is how many meter units one display unit holds (1, or 1,000 for tokens)
- percentages are integer basis points, or whole percent where stated
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Sequence

MICROS_PER_USD = 1_000_000
MICROS_PER_CENT = 10_000
MIN_BILLABLE_SECONDS = 10
MAX_COMPONENT_MICROS = 10_000 * MICROS_PER_USD
MAX_STRIPE_DECIMALS = 12  # Stripe's limit for unit_amount_decimal


@dataclass(frozen=True)
class Tier:
    up_to: int | None  # in meter units (tokens for tokens); None means unlimited
    unit_amount_micros: int  # micros per display unit


def parse_usd_to_micros(value: str | int | float) -> int:
    """Parse a non-negative USD amount into integer micros, exactly.

    Rejects bool, non-finite, negative, more than 6 decimal places, values
    above MAX_COMPONENT_MICROS, and anything that is not a decimal number.
    """
    if isinstance(value, bool):
        raise ValueError("boolean is not a valid USD amount")
    if not isinstance(value, (str, int, float)):
        raise ValueError(f"unsupported USD amount type: {type(value).__name__}")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"not a valid USD amount: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"USD amount must be finite: {value!r}")
    if dec < 0:
        raise ValueError(f"USD amount must not be negative: {value!r}")
    if dec.as_tuple().exponent < -6:
        raise ValueError(f"USD amount has more than 6 decimal places: {value!r}")
    # Bound the magnitude before scaling so huge exponents never reach decimal's
    # Overflow handling.
    if dec > Decimal(MAX_COMPONENT_MICROS // MICROS_PER_USD):
        raise ValueError(f"USD amount exceeds maximum component size: {value!r}")
    return int(dec.scaleb(6))


def line_cents(units: int, unit_amount_micros: int, per: int = 1) -> int:
    """One tier line in cents: `units` meter units at `unit_amount_micros` per `per` meter units.

    Rounded half up to the cent per line, as Stripe rounds each tier line (spike T0 Q1). Integers only.
    """
    if per < 1:
        raise ValueError("per must be at least 1")
    n = units * unit_amount_micros
    d = per * MICROS_PER_CENT
    return (2 * n + d) // (2 * d)


def graduated_lines_cents(quantity: int, tiers: Sequence[Tier], per: int = 1) -> list[tuple[int, int]]:
    """(units, cents) for each graduated tier that has usage, in tier order.

    Each tier prices the units between the previous tier's `up_to` and its own `up_to` (None = unlimited);
    an empty tier has no line. Units beyond the last finite tier cannot be priced and raise ValueError
    rather than being silently dropped.
    """
    if quantity < 0:
        raise ValueError("quantity must not be negative")
    if per < 1:
        raise ValueError("per must be at least 1")
    lines: list[tuple[int, int]] = []
    lower = 0
    for tier in tiers:
        upper = quantity if tier.up_to is None else min(quantity, tier.up_to)
        units = max(0, upper - lower)
        if units:
            lines.append((units, line_cents(units, tier.unit_amount_micros, per)))
        if tier.up_to is None or quantity <= tier.up_to:
            return lines
        lower = tier.up_to
    if quantity > lower:
        raise ValueError("quantity exceeds the highest finite tier")
    return lines


def graduated_charge_cents(quantity: int, tiers: Sequence[Tier], per: int = 1) -> int:
    """Charge for `quantity` meter units under ordered graduated tiers, in cents: the sum of the rounded lines."""
    return sum(cents for _, cents in graduated_lines_cents(quantity, tiers, per))


def stripe_unit_amount_decimal(unit_amount_micros: int, per: int) -> str:
    """Stripe `unit_amount_decimal` for a tier: cents per meter unit (`micros / 10,000 / per`).

    Plain decimal text (no exponent, trailing zeros stripped), at most 12 decimal places, e.g. 120,000 micros
    per minute -> "12", 1,500 micros per 1,000 tokens -> "0.00015".
    """
    if unit_amount_micros < 0:
        raise ValueError("unit_amount_micros must not be negative")
    if per < 1:
        raise ValueError("per must be at least 1")
    value = (Decimal(unit_amount_micros) / Decimal(MICROS_PER_CENT * per)).normalize()
    if value.as_tuple().exponent < -MAX_STRIPE_DECIMALS:
        raise ValueError(f"tier price needs more than {MAX_STRIPE_DECIMALS} decimal places in cents")
    return format(value, "f")


def tiers_from_json(data: list[dict]) -> tuple[Tier, ...]:
    return tuple(
        Tier(
            up_to=None if item["up_to"] is None else int(item["up_to"]),
            unit_amount_micros=int(item["unit_amount_micros"]),
        )
        for item in data
    )


def tiers_to_json(tiers: Sequence[Tier]) -> list[dict]:
    return [{"up_to": t.up_to, "unit_amount_micros": t.unit_amount_micros} for t in tiers]


def apply_percent_off_cents(amount_cents: int, percent_off: int) -> int:
    """Discount `amount_cents` by a whole-number percentage, flooring to the cent."""
    if not 0 <= percent_off <= 100:
        raise ValueError("percent_off must be between 0 and 100")
    return amount_cents * (100 - percent_off) // 100


def billable_minutes(duration_seconds: int) -> int:
    """Round a call duration up to whole minutes; calls under the minimum bill nothing."""
    if duration_seconds < 0:
        raise ValueError("duration must not be negative")
    if duration_seconds < MIN_BILLABLE_SECONDS:
        return 0
    return math.ceil(duration_seconds / 60)


def margin_bps(revenue_cents: int, cost_micros: int) -> int | None:
    """Gross margin in basis points, rounded half up. None when revenue is zero."""
    if revenue_cents == 0:
        return None
    revenue_micros = Decimal(revenue_cents * MICROS_PER_CENT)
    margin = (revenue_micros - Decimal(cost_micros)) * 10_000 / revenue_micros
    return int(margin.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def min_price_micros(cost_micros_per_min: int, floor_bps: int) -> int:
    """Lowest per-minute price (micros) that still earns `floor_bps` margin, rounded up."""
    if not 0 <= floor_bps < 10_000:
        raise ValueError("floor_bps must be in [0, 10000)")
    return -(-(cost_micros_per_min * 10_000) // (10_000 - floor_bps))


def weighted_units(cost_total_micros: int, target_margin_bps: int, ref_price_micros: int, per: int = 1) -> int:
    """Cost-weighted meter units for one event: the units that, at the reference price, earn `target_margin_bps`
    over the event's real cost. Integer maths, rounded up; an event with no cost still bills one unit's worth of
    nothing (0)."""
    if not 0 < target_margin_bps < 10_000:
        raise ValueError("target_margin_bps must be in (0, 10000)")
    if ref_price_micros <= 0 or per <= 0 or cost_total_micros < 0:
        raise ValueError("invalid weighting inputs")
    required_revenue = -(-(cost_total_micros * 10_000) // (10_000 - target_margin_bps))
    return -(-(required_revenue * per) // ref_price_micros)
