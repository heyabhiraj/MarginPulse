"""Usage alerts (self-serve spec §8): a one-time Stripe billing alert per customer on the tenant's meter.

Stripe fires `billing.alert.triggered` about a minute after the usage crosses the threshold (spike T0 Q3), so the
banner built from it is "recently", never real time. The event is read for `customer`, `value`, `alert.id` and
`created` only: pulled events carry the account's default API version.
"""

import json
import logging

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.deps import Principal
from app.models import AuditEvent, EndCustomer, MarginPolicy
from app.stripe_gateway import StripeGateway
from app.units import UnitSpec

log = logging.getLogger(__name__)
TRIGGERED = "usage.alert_triggered"


def set_alert(db: Session, gateway: StripeGateway, *, principal: Principal, end_customer_id: str,
              threshold_units: int | None) -> EndCustomer:
    """Replace the customer's alert (created first, then the previous one is archived); None clears it."""
    ec = db.get(EndCustomer, end_customer_id)
    if ec is None or ec.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=404, detail="Customer not found")
    policy = db.get(MarginPolicy, ec.tenant_id)
    if threshold_units is not None and (policy is None or not policy.stripe_meter_id):
        raise HTTPException(status_code=409, detail="Create a plan first: alerts need your Stripe meter.")
    old_id = ec.stripe_alert_id
    new_id = None
    try:
        if threshold_units is not None:  # create first: a failure leaves the old alert active and the DB unchanged
            new_id = gateway.create_usage_alert(
                title=f"{ec.name} usage threshold", meter_id=policy.stripe_meter_id,
                stripe_customer_id=ec.stripe_customer_id, threshold=threshold_units)
    except Exception:  # noqa: BLE001 - never leak Stripe error text
        db.rollback()
        log.warning("Setting a usage alert failed", exc_info=True)
        raise HTTPException(status_code=502, detail="Stripe could not update the alert")
    if old_id:
        try:
            gateway.archive_alert(old_id)
        except Exception as exc:  # noqa: BLE001
            missing = getattr(exc, "code", None) == "resource_missing"
            if threshold_units is None and not missing:  # clearing must really stop the old alert
                db.rollback()
                log.warning("Archiving a usage alert failed: %s", type(exc).__name__)
                raise HTTPException(status_code=502, detail="Stripe could not update the alert")
            if not missing:  # replacing: the new alert is live; the old one is left behind
                log.warning("Archiving the replaced usage alert failed: %s", type(exc).__name__)
    ec.stripe_alert_id, ec.alert_threshold_units = new_id, threshold_units
    if threshold_units is None:
        record_audit(db, tenant_id=ec.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                     action="usage.alert_removed", subject_type="end_customer", subject_id=ec.id, details={})
    else:
        record_audit(db, tenant_id=ec.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                     action="usage.alert_set", subject_type="end_customer", subject_id=ec.id,
                     details={"threshold_units": threshold_units, "stripe_alert_id": new_id})
    db.commit()
    return ec


def _ref(value) -> str | None:
    return value.get("id") if isinstance(value, dict) else value or None


def on_alert_triggered(db: Session, event: dict, *, tenant_id: str | None = None) -> str:
    """Record a fired alert on its end customer. `tenant_id` scopes it to that tenant's customers (a pulled event)."""
    obj = (event.get("data") or {}).get("object") or {}
    customer = _ref(obj.get("customer"))
    ec = db.scalar(select(EndCustomer).where(EndCustomer.stripe_customer_id == customer)) if customer else None
    if ec is None or (tenant_id is not None and ec.tenant_id != tenant_id):
        return "ignored"
    alert_id = _ref((obj.get("alert") or {}))
    if not alert_id or alert_id != ec.stripe_alert_id:  # an archived, replaced or cleared alert
        return "ignored"
    record_audit(db, tenant_id=ec.tenant_id, actor="stripe", actor_kind="system", action=TRIGGERED,
                 subject_type="end_customer", subject_id=ec.id,
                 details={"threshold_units": ec.alert_threshold_units, "value": obj.get("value"),
                          "alert_id": alert_id, "triggered_at": obj.get("created") or event.get("created")})
    db.commit()
    return "alert"


def active_alerts(db: Session, tenant_id: str, unit: UnitSpec) -> list[dict]:
    """Triggers of the current period (`triggered_at` at or after the customer's period start), newest first."""
    ecs = {ec.id: ec for ec in db.scalars(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id))}
    rows = db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == tenant_id, AuditEvent.action == TRIGGERED)
                      .order_by(AuditEvent.id.desc()))
    out = []
    for row in rows:
        ec = ecs.get(row.subject_id)
        d = json.loads(row.details_json or "{}")
        at = d.get("triggered_at")
        if ec is None or at is None or at < ec.period_start:
            continue
        threshold = d.get("threshold_units") or 0
        out.append({"end_customer_id": ec.id, "name": ec.name, "threshold_units": threshold,
                    "value": d.get("value"), "triggered_at": at,
                    "message": f"{ec.name} passed {threshold:,} {unit.plural} this period"})
    return out
