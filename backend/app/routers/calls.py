from dataclasses import asdict
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.calls import ingest_calls
from app.clock import get_now
from app.database import get_db
from app.deps import Principal, current_principal

router = APIRouter()

MAX_BATCH = 500


class CallBatch(BaseModel):
    calls: list[dict] = Field(min_length=1)


@router.post("/api/v1/calls")
def post_calls(
    body: CallBatch,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
):
    if len(body.calls) > MAX_BATCH:
        raise HTTPException(status_code=413, detail=f"At most {MAX_BATCH} calls per request")
    results = ingest_calls(db, tenant_id=principal.tenant_id, records=body.calls, now=now)
    if results:
        counts = {s: sum(1 for r in results if r.status == s) for s in ("accepted", "duplicate", "rejected")}
        record_audit(
            db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
            action="calls.ingested", subject_type="calls", subject_id="batch", details=counts,
        )
    db.commit()
    return {"results": [asdict(r) for r in results]}
