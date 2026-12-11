"""Integer money helpers.

Conventions (never use float arithmetic for money):
- prices and revenue are integer cents
- vendor costs are integer micros (1 USD = 1,000,000 micros)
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


@dataclass(frozen=True)
class Tier:
    up_to: int | None  # None means unlimited
    unit_amount_cents: int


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


def graduated_charge_cents(quantity: int, tiers: Sequence[Tier]) -> int:
    """Charge for `quantity` units under ordered graduated tiers, in cents.

    Each tier prices the units between the previous tier's `up_to` and its own
    `up_to` (None = unlimited). Units beyond the last finite tier cannot be
    priced and raise ValueError rather than being silently dropped.
    """
    if quantity < 0:
        raise ValueError("quantity must not be negative")
    total = 0
    lower = 0
    for tier in tiers:
        if tier.up_to is None:
            upper = quantity
        else:
            upper = min(quantity, tier.up_to)
        units = max(0, upper - lower)
        total += units * tier.unit_amount_cents
        if tier.up_to is None or quantity <= tier.up_to:
            return total
        lower = tier.up_to
    if quantity > lower:
        raise ValueError("quantity exceeds the highest finite tier")
    return total


def tiers_from_json(data: list[dict]) -> tuple[Tier, ...]:
    return tuple(
        Tier(
            up_to=None if item["up_to"] is None else int(item["up_to"]),
            unit_amount_cents=int(item["unit_amount_cents"]),
        )
        for item in data
    )


def tiers_to_json(tiers: Sequence[Tier]) -> list[dict]:
    return [{"up_to": t.up_to, "unit_amount_cents": t.unit_amount_cents} for t in tiers]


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
