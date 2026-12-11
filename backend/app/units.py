"""Usage units: what an event's quantity means, how a price is quoted, and each tenant's Stripe meter.

One unit and one meter per company (spec §4). Prices are entered per display unit; `per` is how many meter
units one display unit holds (1, or 1,000 for tokens). Meter quantities equal display quantities for all units.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Tenant
from app.money import billable_minutes

UNITS = ("minutes", "tokens", "requests", "custom")
DEFAULT_CUSTOM_LABEL = "unit"


@dataclass(frozen=True)
class UnitSpec:
    unit: str
    per: int  # meter units per display unit (the price is per `per` meter units)
    singular: str
    plural: str
    price_suffix: str


_FIXED = {
    "minutes": UnitSpec("minutes", 1, "minute", "minutes", "/min"),
    "tokens": UnitSpec("tokens", 1000, "token", "tokens", "/1K tokens"),
    "requests": UnitSpec("requests", 1, "request", "requests", "/request"),
}


def _plural(label: str) -> str:
    """English plural of a singular label's last word: page → pages, box → boxes, query → queries."""
    if re.search(r"(s|x|z|ch|sh)$", label):
        return label + "es"
    if re.search(r"[^aeiou]y$", label):
        return label[:-1] + "ies"
    return label + "s"


def unit_spec(unit: str | None, unit_label: str | None = None) -> UnitSpec:
    """The display spec of a unit; None (not picked yet) is minutes. `unit_label` is the singular custom label."""
    if unit is None:
        return _FIXED["minutes"]
    if unit in _FIXED:
        return _FIXED[unit]
    if unit != "custom":
        raise ValueError(f"unknown usage unit: {unit!r}")
    label = " ".join((unit_label or "").split()) or DEFAULT_CUSTOM_LABEL
    return UnitSpec("custom", 1, label, _plural(label), f"/{label}")


def billable_units(unit: str, raw_quantity: int) -> int:
    """Billable meter units for one event: minutes take seconds (rounded up, as today); other units count as sent."""
    if unit == "minutes":
        return billable_minutes(raw_quantity)
    if unit not in UNITS:
        raise ValueError(f"unknown usage unit: {unit!r}")
    if raw_quantity < 0:
        raise ValueError("quantity must not be negative")
    return raw_quantity


def tenant_unit(db: Session, tenant_id: str) -> UnitSpec:
    """The tenant's unit spec; a tenant without a row, or without a unit yet, is minutes."""
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        return unit_spec(None)
    return unit_spec(tenant.usage_unit, tenant.unit_label)


def meter_event_name(tenant: Tenant | None) -> str:
    """Stripe meter event name: seeded tenants keep `voice_minutes`; self-serve ones get `mp_usage_<tenant id>`."""
    if tenant is None or tenant.source != "self_serve":
        return settings.voice_meter_event_name
    return "mp_usage_" + re.sub(r"[^a-z0-9_]", "_", tenant.id)
