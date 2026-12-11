import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.clock import get_now
from app.config import settings
from app.customers import AddCustomerIn, CustomerError, add_customer, plan_collection
from app.database import get_db
from app.deps import Principal, require_session
from app.gateways import get_gateway
from app.models import PricingPlan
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
        raise HTTPException(status_code=502, detail="Stripe could not create the customer")
    plan = db.get(PricingPlan, (ec.tenant_id, ec.plan_key))
    return {"id": ec.id, "external_ref": ec.external_ref, "name": ec.name, "plan_key": ec.plan_key,
            "stripe_customer_id": ec.stripe_customer_id, "stripe_subscription_id": ec.stripe_subscription_id,
            "collection": plan_collection(plan)}
