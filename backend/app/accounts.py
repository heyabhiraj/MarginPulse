"""Self-serve registration and team members."""

import secrets
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.deps import Principal
from app.models import DashboardUser, MarginPolicy, Tenant
from app.security import hash_password
from app.tenants import new_tenant_id

DUPLICATE_EMAIL = "An account with this email already exists."


class EmailTaken(Exception):
    pass


def _email_taken(db: Session, email: str) -> bool:
    return db.scalar(select(DashboardUser.id).where(DashboardUser.email == email)) is not None


def register_company(db: Session, *, company_name: str, email: str, password: str, now: datetime) -> DashboardUser:
    email = email.strip().lower()
    if _email_taken(db, email):
        raise EmailTaken(DUPLICATE_EMAIL)
    tenant_id = new_tenant_id(company_name)
    while db.get(Tenant, tenant_id) is not None:
        tenant_id = new_tenant_id(company_name)
    name = company_name.strip()
    db.add(Tenant(id=tenant_id, name=name, source="self_serve", usage_unit=None, created_at=now))
    user = DashboardUser(customer_id=tenant_id, email=email, role="finance_admin", password_hash=hash_password(password))
    db.add(user)
    db.add(MarginPolicy(tenant_id=tenant_id, enforcement_mode="shadow", floor_bps=2500, at_risk_band_bps=500, notice_days=14))
    record_audit(db, tenant_id=tenant_id, actor=email, actor_kind="user", action="tenant.registered",
                 subject_type="tenant", subject_id=tenant_id, details={"company_name": name, "email": email})
    try:
        db.commit()
    except IntegrityError:  # a concurrent registration took the email
        db.rollback()
        raise EmailTaken(DUPLICATE_EMAIL) from None
    return user


def add_member(db: Session, *, principal: Principal, email: str, role: str) -> tuple[DashboardUser, str]:
    email = email.strip().lower()
    if _email_taken(db, email):
        raise EmailTaken(DUPLICATE_EMAIL)
    password = secrets.token_urlsafe(12)
    user = DashboardUser(customer_id=principal.tenant_id, email=email, role=role, password_hash=hash_password(password))
    db.add(user)
    record_audit(db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind="user", action="team.member_added",
                 subject_type="user", subject_id=email, details={"email": email, "role": role})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise EmailTaken(DUPLICATE_EMAIL) from None
    return user, password


def list_members(db: Session, tenant_id: str) -> list[DashboardUser]:
    return list(db.scalars(select(DashboardUser).where(DashboardUser.customer_id == tenant_id).order_by(DashboardUser.id)))
