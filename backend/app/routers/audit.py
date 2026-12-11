import json
from dataclasses import asdict
from datetime import timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.chain import verify_chain
from app.database import get_db
from app.deps import Principal, require_session
from app.models import AuditEvent

router = APIRouter()

KIND_PREFIXES = {
    "decisions": ("deal.",),
    "invoices": ("invoice.",),
    "calls": ("calls.", "usage.", "meter.", "demo."),
    "settings": ("policy.", "checkout.", "customer.", "tenant.", "team.", "stripe.", "plan."),
}


def _details(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return value or {}


@router.get("/api/v1/audit")
def list_audit(kind: Literal["decisions", "invoices", "calls", "settings"] | None = None,
               limit: int = Query(100, ge=1, le=500),
               principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    stmt = select(AuditEvent).where(AuditEvent.tenant_id == principal.tenant_id)
    if kind:
        stmt = stmt.where(or_(*(AuditEvent.action.startswith(p) for p in KIND_PREFIXES[kind])))
    rows = db.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit)).all()
    return {"items": [{
        "id": e.id, "actor": e.actor, "actor_kind": e.actor_kind, "action": e.action,
        "subject_type": e.subject_type, "subject_id": e.subject_id, "details": _details(e.details_json),
        "created_at": (e.created_at if e.created_at.tzinfo else e.created_at.replace(tzinfo=timezone.utc)).isoformat(),
    } for e in rows]}


@router.get("/api/v1/audit/verify")
def verify_audit(principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    return {chain: asdict(verify_chain(db, tenant_id=principal.tenant_id, chain=chain)) for chain in ("calls", "audit")}
