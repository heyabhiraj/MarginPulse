from dataclasses import asdict
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import verification
from app.clock import get_now
from app.database import get_db
from app.deps import Principal, current_principal, require_finance_admin, require_session
from app.gateways import get_gateway
from app.models import EndCustomer, InvoiceVerification
from app.stripe_gateway import StripeGateway
from app.units import tenant_unit

router = APIRouter()


class ReleaseBody(BaseModel):
    reason: str


def _iso(value: datetime) -> str:
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def invoice_item(db: Session, row: InvoiceVerification, customer: str | None) -> dict:
    preview = verification.footer_text(db, row) if row.status in ('held', 'waiting') else None
    return {
        "stripe_invoice_id": row.stripe_invoice_id, "end_customer_id": row.end_customer_id, "customer": customer,
        "period_start": row.period_start, "period_end": row.period_end, "status": row.status,
        "stripe_quantity": row.stripe_quantity, "ledger_quantity": row.ledger_quantity,
        "stripe_amount_cents": row.stripe_amount_cents, "expected_amount_cents": row.expected_amount_cents,
        "correction_cents": row.correction_cents, "invoice_total_cents": row.invoice_total_cents,
        "ledger_cost_micros": row.ledger_cost_micros, "realized_margin_bps": row.realized_margin_bps,
        "card_last4": row.card_last4, "diff_json": row.diff_json,
        "first_seen_at": _iso(row.first_seen_at), "updated_at": _iso(row.updated_at),
        "collection_method": row.collection_method, "hosted_invoice_url": row.hosted_invoice_url,
        "due_date": row.due_date, "footer_text": row.footer_text, "footer_preview": preview,
    }


def _own_row(db: Session, principal: Principal, invoice_id: str) -> InvoiceVerification:
    row = db.get(InvoiceVerification, invoice_id)
    if row is None or row.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return row


def _respond(db: Session, row_id: str) -> dict:
    row = db.get(InvoiceVerification, row_id)
    ec = db.get(EndCustomer, row.end_customer_id)
    return invoice_item(db, row, ec.name if ec else None)


def _call(fn, **kwargs):
    try:
        return fn(**kwargs)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/v1/invoices")
def list_invoices(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    rows = db.execute(
        select(InvoiceVerification, EndCustomer.name)
        .join(EndCustomer, EndCustomer.id == InvoiceVerification.end_customer_id)
        .where(InvoiceVerification.tenant_id == principal.tenant_id)
        .order_by(InvoiceVerification.first_seen_at.desc(), InvoiceVerification.stripe_invoice_id.desc())).all()
    held = db.scalar(select(func.count()).select_from(InvoiceVerification).where(
        InvoiceVerification.tenant_id == principal.tenant_id, InvoiceVerification.status == "held"))
    return {"items": [invoice_item(db, row, name) for row, name in rows], "held_count": held or 0,
            "unit": asdict(tenant_unit(db, principal.tenant_id))}


@router.post("/api/v1/invoices/{invoice_id}/recheck")
def recheck(invoice_id: str, principal: Principal = Depends(require_session), db: Session = Depends(get_db),
            gateway: StripeGateway = Depends(get_gateway), now: datetime = Depends(get_now)):
    _own_row(db, principal, invoice_id)
    _call(verification.verify_invoice, db=db, gateway=gateway, invoice_id=invoice_id, now=int(now.timestamp()))
    return _respond(db, invoice_id)


@router.post("/api/v1/invoices/{invoice_id}/correct")
def correct(invoice_id: str, principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db),
            gateway: StripeGateway = Depends(get_gateway), now: datetime = Depends(get_now)):
    _own_row(db, principal, invoice_id)
    _call(verification.apply_correction, db=db, gateway=gateway, principal=principal, invoice_id=invoice_id,
          now=int(now.timestamp()))
    return _respond(db, invoice_id)


@router.post("/api/v1/invoices/{invoice_id}/release")
def release(invoice_id: str, body: ReleaseBody, principal: Principal = Depends(require_finance_admin),
            db: Session = Depends(get_db), gateway: StripeGateway = Depends(get_gateway)):
    _own_row(db, principal, invoice_id)
    _call(verification.release_invoice, db=db, gateway=gateway, principal=principal, invoice_id=invoice_id,
          reason=body.reason)
    return _respond(db, invoice_id)
