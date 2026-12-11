from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.billing import hash_api_key
from app.database import get_db
from app.models import APIKey, DashboardUser
from app.security import session_user_id, verify_dashboard_session


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    kind: Literal["user", "api", "agent"]  # agent: the MCP server; it can only propose (require_session)
    actor: str
    role: Literal["finance_admin", "deal_desk", "integration"]


def session_user(request: Request, db: Session) -> DashboardUser | None:
    """Resolve the signed-in dashboard user from the session cookie, or None.

    Tokens carry the user id; legacy tokens without one fall back to the tenant's first user.
    """
    token = request.cookies.get("marginpulse_session")
    customer_id = verify_dashboard_session(token) if token else None
    if not customer_id:
        return None
    user_id = session_user_id(token)
    if user_id is not None:
        user = db.get(DashboardUser, user_id)
        if user is not None and user.customer_id != customer_id:
            return None
    else:
        user = db.scalar(select(DashboardUser).where(DashboardUser.customer_id == customer_id).order_by(DashboardUser.id))
    if user and verify_dashboard_session(token, user.session_version):
        return user
    return None


def authenticate(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> str:
    if x_api_key:
        key = db.scalar(select(APIKey).where(APIKey.key_hash == hash_api_key(x_api_key), APIKey.revoked_at.is_(None)))
        if key:
            return key.customer_id
    user = session_user(request, db)
    if user:
        return user.customer_id
    raise HTTPException(status_code=401, detail="A valid API key or dashboard session is required")


def require_dashboard_user(request: Request, db: Session) -> DashboardUser:
    user = session_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="A valid dashboard session is required")
    return user


def current_principal(
    request: Request,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> Principal:
    if x_api_key:
        key = db.scalar(select(APIKey).where(APIKey.key_hash == hash_api_key(x_api_key), APIKey.revoked_at.is_(None)))
        if key:
            return Principal(tenant_id=key.customer_id, kind="api", actor=f"api:{key.name}", role="integration")
    user = session_user(request, db)
    if user:
        return Principal(tenant_id=user.customer_id, kind="user", actor=user.email, role=user.role)
    raise HTTPException(status_code=401, detail="A valid API key or dashboard session is required")


def require_session(principal: Principal = Depends(current_principal)) -> Principal:
    if principal.kind != "user":
        raise HTTPException(status_code=403, detail="This action needs a signed-in user")
    return principal


def require_finance_admin(principal: Principal = Depends(require_session)) -> Principal:
    if principal.role != "finance_admin":
        raise HTTPException(status_code=403, detail="Only finance admins can do this")
    return principal


def require_feature(name: str):
    """Dependency factory: the route answers 404 while the feature flag is off."""
    def dependency() -> None:
        if not getattr(settings, f"feature_{name}", False):
            raise HTTPException(status_code=404, detail="Not found")
    return dependency
