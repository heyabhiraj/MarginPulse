from dataclasses import asdict
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.clock import get_now
from app.database import get_db
from app import reconcile
from app.deps import Principal, current_principal, require_feature, require_finance_admin
from app.gateways import get_gateway
from app.stripe_gateway import StripeGateway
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


class CancelBody(BaseModel):
    end_customer_id: str = Field(min_length=1)
    identifiers: list[str] = Field(min_length=1)


@router.get("/api/v1/usage/reconcile", dependencies=[Depends(require_feature("cancel_at_source"))])
def get_reconcile(principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db),
                  gateway: StripeGateway = Depends(get_gateway), now: datetime = Depends(get_now)):
    return {"customers": reconcile.reconcile(db, gateway, tenant_id=principal.tenant_id, now=int(now.timestamp())),
            "note": "Stripe takes about 90 seconds to reflect a cancellation."}


@router.post("/api/v1/usage/cancel-at-source", dependencies=[Depends(require_feature("cancel_at_source"))])
def post_cancel_at_source(body: CancelBody, principal: Principal = Depends(require_finance_admin),
                          db: Session = Depends(get_db), gateway: StripeGateway = Depends(get_gateway),
                          now: datetime = Depends(get_now)):
    cancelled = reconcile.cancel_at_source(db, gateway, principal=principal, end_customer_id=body.end_customer_id,
                                           identifiers=body.identifiers, now=int(now.timestamp()))
    return {"cancelled": cancelled}
