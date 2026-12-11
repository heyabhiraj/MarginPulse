"""Tenant rows: one per company (seeded demo tenants and self-serve registrations)."""

from sqlalchemy.orm import Session

from app.models import Tenant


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
