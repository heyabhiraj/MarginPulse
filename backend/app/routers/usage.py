from dataclasses import asdict
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.clock import get_now
from app.database import get_db
from app.deps import Principal, current_principal
from app.models import Tenant
from app.usage import MAX_EVENTS, ingest_usage

router = APIRouter()


class UsageBatch(BaseModel):
    events: list[dict] = Field(min_length=1)


@router.post("/api/v1/usage")
def post_usage(
    body: UsageBatch,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
):
    if len(body.events) > MAX_EVENTS:
        raise HTTPException(status_code=413, detail=f"At most {MAX_EVENTS} events per request")
    tenant = db.get(Tenant, principal.tenant_id)
    if tenant is None or tenant.usage_unit is None:
        raise HTTPException(status_code=409, detail="Choose your unit and create a plan first.")
    results = ingest_usage(db, tenant_id=principal.tenant_id, records=body.events, now=now)
    counts = {s: sum(1 for r in results if r.status == s) for s in ("accepted", "duplicate", "rejected")}
    record_audit(
        db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
        action="usage.ingested", subject_type="usage", subject_id="batch", details=counts,
    )
    db.commit()
    return {"results": [asdict(r) for r in results]}
