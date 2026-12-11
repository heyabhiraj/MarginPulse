"""Cancel at source: withdraw surplus meter events from Stripe before the period closes (spike T0 Q2).

Only identifiers MarginPulse itself recorded (demo duplicate injections) can be cancelled. Stripe cancels within
24 hours of the event; a cancel before the draft invoice exists is picked up, after it the draft does not change.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.deps import Principal
from app.models import AuditEvent, Call, EndCustomer, MarginPolicy, MeterBatch, Tenant
from app.stripe_gateway import MeterEventNotCancellable, StripeGateway
from app.units import meter_event_name

WINDOW_HOURS = 24
NOT_RECORDED = "Only identifiers MarginPulse recorded can be cancelled."
PERIOD_CLOSED = "The period has closed. Use an invoice correction instead."
TOO_OLD = "Stripe only cancels usage within 24 hours. Use an invoice correction instead."
STRIPE_REFUSED = "Stripe no longer accepts a cancel for this event (older than 24 hours or already cancelled)."


@dataclass
class KnownIdentifier:
    identifier: str
    units: int
    timestamp: int
    recorded_at: datetime


def _wall_now() -> datetime:
    return datetime.now(timezone.utc)


def _details(ev: AuditEvent) -> dict:
    raw = ev.details_json
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _cancelled(db: Session, tenant_id: str) -> set[str]:
    out = set()
    for ev in db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == tenant_id,
                                                  AuditEvent.action == "usage.cancelled_at_source")):
        ident = _details(ev).get("identifier")
        if isinstance(ident, str):
            out.add(ident)
    return out


def known_identifiers(db: Session, *, tenant_id: str, end_customer_id: str) -> list[KnownIdentifier]:
    """Identifiers recorded for the customer (injected duplicates), minus those already cancelled."""
    cancelled = _cancelled(db, tenant_id)
    out = []
    for ev in db.scalars(select(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id, AuditEvent.action == "demo.injected_duplicate",
            AuditEvent.subject_type == "end_customer", AuditEvent.subject_id == end_customer_id
    ).order_by(AuditEvent.id)):
        d = _details(ev)
        units = d.get("units", d.get("minutes"))
        ident = d.get("identifier")
        if not isinstance(ident, str) or not isinstance(units, int) or ident in cancelled:
            continue
        recorded = ev.created_at if ev.created_at.tzinfo else ev.created_at.replace(tzinfo=timezone.utc)
        out.append(KnownIdentifier(ident, units, int(d.get("timestamp") or 0), recorded))
    return out


def _within_window(item: KnownIdentifier) -> bool:
    return (_wall_now() - item.recorded_at).total_seconds() < WINDOW_HOURS * 3600


def offer(db: Session, gateway: StripeGateway, ec: EndCustomer) -> dict:
    """`cancellable`, `cancel_allowed` and `reason` for one customer."""
    known = known_identifiers(db, tenant_id=ec.tenant_id, end_customer_id=ec.id)
    if not known:
        return {"cancellable": [], "cancel_allowed": False, "reason": None}
    if gateway.customer_now(ec.stripe_customer_id) >= ec.period_end:
        return {"cancellable": [], "cancel_allowed": False, "reason": PERIOD_CLOSED}
    fresh = [k for k in known if _within_window(k)]
    if not fresh:
        return {"cancellable": [], "cancel_allowed": False, "reason": TOO_OLD}
    return {"cancellable": [{"identifier": k.identifier, "units": k.units} for k in fresh],
            "cancel_allowed": True, "reason": None}


def reconcile(db: Session, gateway: StripeGateway, *, tenant_id: str, now: int) -> list[dict]:
    policy = db.get(MarginPolicy, tenant_id)
    meter_id = policy.stripe_meter_id if policy else None
    out = []
    for ec in db.scalars(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id,
                                                   EndCustomer.stripe_customer_id.is_not(None))
                         .order_by(EndCustomer.external_ref)):
        ledger = int(db.scalar(select(func.coalesce(func.sum(MeterBatch.value), 0)).where(
            MeterBatch.end_customer_id == ec.id, MeterBatch.status == "sent")) or 0)
        pending = int(db.scalar(
            select(func.coalesce(func.sum(Call.billable_minutes), 0))
            .select_from(Call).outerjoin(MeterBatch, Call.meter_batch_id == MeterBatch.id)
            .where(Call.end_customer_id == ec.id, (MeterBatch.id.is_(None)) | (MeterBatch.status != "sent"))) or 0)
        stripe = gateway.meter_event_total(meter_id=meter_id, stripe_customer_id=ec.stripe_customer_id,
                                           start=ec.period_start, end=now + 300)
        out.append({"end_customer_id": ec.id, "external_ref": ec.external_ref, "name": ec.name,
                    "ledger_units": ledger, "stripe_units": stripe, "pending_units": pending,
                    "surplus_units": max(stripe - ledger, 0), **offer(db, gateway, ec)})
    return out


def cancel_at_source(db: Session, gateway: StripeGateway, *, principal: Principal, end_customer_id: str,
                     identifiers: list[str], now: int) -> list[str]:
    ec = db.get(EndCustomer, end_customer_id)
    if ec is None or ec.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=404, detail="End customer not found")
    known = {k.identifier: k for k in known_identifiers(db, tenant_id=ec.tenant_id, end_customer_id=ec.id)}
    chosen = list(dict.fromkeys(identifiers))
    if not chosen or any(i not in known for i in chosen):
        raise HTTPException(status_code=409, detail=NOT_RECORDED)
    if gateway.customer_now(ec.stripe_customer_id) >= ec.period_end:
        raise HTTPException(status_code=409, detail=PERIOD_CLOSED)
    if any(not _within_window(known[i]) for i in chosen):
        raise HTTPException(status_code=409, detail=TOO_OLD)
    event_name = meter_event_name(db.get(Tenant, ec.tenant_id))
    for ident in chosen:
        try:
            gateway.cancel_meter_event(event_name=event_name, identifier=ident)
        except MeterEventNotCancellable:
            raise HTTPException(status_code=409, detail=STRIPE_REFUSED) from None
        # Audit + commit per identifier: a later failure never leaves a Stripe cancel without its audit row.
        record_audit(db, tenant_id=ec.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                     action="usage.cancelled_at_source", subject_type="end_customer", subject_id=ec.id,
                     details={"identifier": ident, "units": known[ident].units})
        db.commit()
    return chosen
