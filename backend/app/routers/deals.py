from dataclasses import asdict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import deals, quotes
from app.clock import get_now
from app.database import get_db
from app.deps import Principal, current_principal, require_feature, require_finance_admin, require_session
from app.gateways import get_gateway
from app.models import DealRequest, EndCustomer
from app.stripe_gateway import StripeGateway

router = APIRouter()


class EvaluateBody(BaseModel):
    end_customer_id: str
    kind: Literal["discount", "reprice"]
    percent_off: int | None = None
    plan_key: str | None = None


class DealBody(EvaluateBody):
    duration: Literal["once", "forever"] | None = None


class ApproveBody(BaseModel):
    reason: str


@router.post("/api/v1/deals/evaluate")
def evaluate(body: EvaluateBody, principal: Principal = Depends(current_principal),
             db: Session = Depends(get_db), now: datetime = Depends(get_now)):
    decision = deals.evaluate_request(db, tenant_id=principal.tenant_id, end_customer_id=body.end_customer_id,
                                      kind=body.kind, percent_off=body.percent_off, plan_key=body.plan_key, now=now)
    return asdict(decision)


@router.post("/api/v1/deals")
def create_deal(body: DealBody, principal: Principal = Depends(current_principal), db: Session = Depends(get_db),
                gateway: StripeGateway = Depends(get_gateway), now: datetime = Depends(get_now)):
    deal = deals.submit_request(
        db, gateway, principal=principal, end_customer_id=body.end_customer_id, kind=body.kind,
        percent_off=body.percent_off, duration=body.duration, plan_key=body.plan_key,
        requester_kind="user" if principal.kind == "user" else "api", now=now)
    return deals.deal_item(db, deal)


@router.get("/api/v1/deals")
def list_deals(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    names = dict(db.execute(select(EndCustomer.id, EndCustomer.name).where(EndCustomer.tenant_id == principal.tenant_id)).all())
    rows = db.scalars(select(DealRequest).where(DealRequest.tenant_id == principal.tenant_id)
                      .order_by(DealRequest.created_at.desc()).limit(100)).all()
    pending = db.scalars(select(DealRequest).where(DealRequest.tenant_id == principal.tenant_id,
                                                   DealRequest.status == "override_pending")
                         .order_by(DealRequest.created_at.desc())).all()
    return {"items": [deals.deal_item(db, d, names) for d in rows],
            "pending": [deals.deal_item(db, d, names) for d in pending]}


@router.post("/api/v1/deals/{deal_id}/override-request")
def override_request(deal_id: str, principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    return deals.deal_item(db, deals.request_override(db, principal=principal, deal_id=deal_id))


@router.post("/api/v1/deals/{deal_id}/approve")
def approve(deal_id: str, body: ApproveBody, principal: Principal = Depends(require_finance_admin),
            db: Session = Depends(get_db), gateway: StripeGateway = Depends(get_gateway)):
    return deals.deal_item(db, deals.approve_override(db, gateway, principal=principal, deal_id=deal_id,
                                                      reason=body.reason))


@router.post("/api/v1/deals/{deal_id}/retry")
def retry(deal_id: str, principal: Principal = Depends(require_session), db: Session = Depends(get_db),
          gateway: StripeGateway = Depends(get_gateway)):
    return deals.deal_item(db, deals.retry_deal(db, gateway, principal=principal, deal_id=deal_id))


@router.post("/api/v1/deals/{deal_id}/quote", dependencies=[Depends(require_feature("quotes"))])
def create_quote(deal_id: str, principal: Principal = Depends(require_session), db: Session = Depends(get_db),
                gateway: StripeGateway = Depends(get_gateway)):
    return deals.deal_item(db, quotes.create_deal_quote(db, gateway, principal=principal, deal_id=deal_id))


@router.get("/api/v1/deals/{deal_id}/quote/pdf", dependencies=[Depends(require_feature("quotes"))])
def quote_pdf(deal_id: str, principal: Principal = Depends(require_session), db: Session = Depends(get_db),
              gateway: StripeGateway = Depends(get_gateway)):
    """Stripe's quote PDF needs the tenant's secret key, so it is served from here and never linked directly."""
    pdf = quotes.deal_quote_pdf(db, gateway, principal=principal, deal_id=deal_id)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="quote-{deal_id}.pdf"'})
