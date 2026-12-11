import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.clock import get_now
from app.config import settings
from app.customers import AddCustomerIn, CustomerError, add_customer, plan_collection
from app.database import get_db
from app import alerts
from app.deps import Principal, require_feature, require_finance_admin, require_session
from app.gateways import get_gateway
from app.audit import record_audit
from app.models import EndCustomer, PricingPlan
from app.stripe_gateway import StripeGateway

log = logging.getLogger(__name__)
router = APIRouter()


@router.post("/api/v1/customers", status_code=201)
def add(body: AddCustomerIn, principal: Principal = Depends(require_session), db: Session = Depends(get_db),
        gateway: StripeGateway = Depends(get_gateway), now: datetime = Depends(get_now)):
    if body.test_clock and (settings.app_env != "development" or not settings.demo_console):
        raise HTTPException(status_code=403, detail="Test clocks are only available with the demo console")
    try:
        ec = add_customer(db, gateway, principal=principal, body=body, now=now)
    except CustomerError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    except Exception:  # noqa: BLE001 - never leak Stripe error text
        db.rollback()
        log.warning("Adding a customer failed", exc_info=True)
        raise HTTPException(status_code=502,
                            detail="Stripe could not create the customer. Check the email and billing country.")
    plan = db.get(PricingPlan, (ec.tenant_id, ec.plan_key))
    return {"id": ec.id, "external_ref": ec.external_ref, "name": ec.name, "plan_key": ec.plan_key,
            "stripe_customer_id": ec.stripe_customer_id, "stripe_subscription_id": ec.stripe_subscription_id,
            "collection": plan_collection(plan)}


@router.post("/api/v1/customers/{customer_id}/portal")
def portal(customer_id: str, principal: Principal = Depends(require_session), db: Session = Depends(get_db),
           gateway: StripeGateway = Depends(get_gateway)):
    """Stripe Customer Portal link (invoice history + payment method update) for one of this tenant's customers."""
    ec = db.get(EndCustomer, customer_id)
    if ec is None or ec.tenant_id != principal.tenant_id or not ec.stripe_customer_id:
        raise HTTPException(status_code=404, detail="Customer not found")
    return_url = f"{settings.dashboard_origin.rstrip('/')}/dashboard/customers/{ec.id}"
    try:
        url = gateway.create_portal_session(customer=ec.stripe_customer_id, return_url=return_url)
    except Exception:  # noqa: BLE001 - never leak Stripe error text
        log.warning("Creating a portal session failed", exc_info=True)
        raise HTTPException(status_code=502, detail="Stripe could not create the portal link")
    record_audit(db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                 action="customer.portal_link_created", subject_type="customer", subject_id=ec.id, details={})
    db.commit()
    return {"url": url}


class AlertIn(BaseModel):
    threshold_units: int | None = Field(gt=0)


@router.put("/api/v1/customers/{customer_id}/alert", dependencies=[Depends(require_feature("usage_alerts"))])
def put_alert(customer_id: str, body: AlertIn, principal: Principal = Depends(require_finance_admin),
              db: Session = Depends(get_db), gateway: StripeGateway = Depends(get_gateway)):
    """Set (or, with null, clear) the usage alert of one customer: a Stripe billing alert on the tenant's meter."""
    ec = alerts.set_alert(db, gateway, principal=principal, end_customer_id=customer_id,
                          threshold_units=body.threshold_units)
    return {"end_customer_id": ec.id, "threshold_units": ec.alert_threshold_units,
            "stripe_alert_id": ec.stripe_alert_id}
