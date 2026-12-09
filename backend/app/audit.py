from datetime import datetime, timezone
from typing import Literal

from sqlalchemy.orm import Session

from app.chain import append_link, audit_payload, canonical_json
from app.models import AuditEvent


def record_audit(
    db: Session,
    *,
    tenant_id: str,
    actor: str,
    actor_kind: Literal["user", "api", "agent", "system"],
    action: str,
    subject_type: str,
    subject_id: str,
    details: dict,
    request_id: str | None = None,
) -> AuditEvent:
    """Append a hash-chained audit event to the session. Does not commit."""
    event = AuditEvent(
        tenant_id=tenant_id, actor=actor, actor_kind=actor_kind, action=action,
        subject_type=subject_type, subject_id=subject_id, details_json=canonical_json(details),
        request_id=request_id, created_at=datetime.now(timezone.utc).replace(microsecond=0),
        prev_hash="", row_hash="")
    event.prev_hash, event.row_hash = append_link(
        db, tenant_id=tenant_id, chain="audit", payload=audit_payload(event))
    db.add(event)
    return event
