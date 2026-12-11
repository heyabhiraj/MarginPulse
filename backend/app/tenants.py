"""Tenant rows: one per company (seeded demo tenants and self-serve registrations)."""

import re
import secrets
import string

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Tenant
from app.units import unit_spec


def ensure_tenant(db: Session, tenant_id: str, *, name: str | None = None, source: str = "seeded",
                  usage_unit: str | None = "minutes") -> Tenant:
    """Return the tenant row, adding it to the session when missing (no commit).

    An existing row keeps its source and unit; only an explicitly given name is applied to it.
    """
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:  # also catch a row added earlier in this session but not flushed yet
        tenant = next((o for o in db.new if isinstance(o, Tenant) and o.id == tenant_id), None)
    if tenant is None:
        tenant = Tenant(id=tenant_id, name=name or tenant_id, source=source, usage_unit=usage_unit)
        db.add(tenant)
    elif name is not None:
        tenant.name = name
    return tenant


FEATURES = ("cancel_at_source", "usage_alerts", "quotes")


def new_tenant_id(company_name: str) -> str:
    """Lowercase slug of the name (max 40 chars) plus a 4-char random suffix, e.g. acme-legal-x7k2."""
    slug = "-".join(re.findall(r"[a-z0-9]+", company_name.lower()))[:40].strip("-") or "company"
    suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(4))
    return f"{slug}-{suffix}"


def tenant_summary(db: Session, tenant_id: str) -> dict:
    tenant = db.get(Tenant, tenant_id)
    unit = unit_spec(tenant.usage_unit, tenant.unit_label) if tenant else unit_spec(None)  # no unit yet → minutes
    return {
        "id": tenant_id,
        "name": tenant.name if tenant else tenant_id,
        "source": tenant.source if tenant else "seeded",
        "usage_unit": tenant.usage_unit if tenant else "minutes",
        "unit_label": tenant.unit_label if tenant else None,
        "per": unit.per,
        "price_suffix": unit.price_suffix,
        "singular": unit.singular,
        "plural": unit.plural,
        "stripe_connected": bool(tenant and tenant.stripe_key_enc),
        "stripe_account_id": tenant.stripe_account_id if tenant else None,
        "features": {name: bool(getattr(settings, f"feature_{name}", False)) for name in FEATURES},
    }
