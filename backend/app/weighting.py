"""Cost-weighted billing: scale an event's billed units to its real cost.

A plan with billing_basis "cost_weighted" bills each event at the units that, at the plan's first-tier price,
earn target_margin_bps over that event's cost. Everything downstream (Stripe meter events, the R4 check, margin
revenue) already runs on billed units, so it stays consistent.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EndCustomer, PricingPlan
from app.money import tiers_from_json, weighted_units


@dataclass(frozen=True)
class Weighting:
    target_margin_bps: int
    ref_price_micros: int

    def units(self, cost_total_micros: int, per: int = 1) -> int:
        return weighted_units(cost_total_micros, self.target_margin_bps, self.ref_price_micros, per)


def weightings(db: Session, tenant_id: str) -> dict[str, Weighting]:
    """end_customer_id -> Weighting, only for customers on a usable cost-weighted plan."""
    plans: dict[str, Weighting] = {}
    for plan in db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == tenant_id,
                                                      PricingPlan.billing_basis == "cost_weighted")):
        if not plan.target_margin_bps or not plan.tiers_json:
            continue
        ref = tiers_from_json(plan.tiers_json)[0].unit_amount_micros
        if ref > 0:
            plans[plan.plan_key] = Weighting(plan.target_margin_bps, ref)
    if not plans:
        return {}
    return {c.id: plans[c.plan_key] for c in db.scalars(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id))
            if c.plan_key in plans}
