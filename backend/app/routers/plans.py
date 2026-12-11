from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import Principal, current_principal, require_finance_admin
from app.gateways import get_gateway
from app.plans import PlanIn, create_plan, plan_item, plans_payload, require_self_serve, update_plan
from app.stripe_gateway import StripeGateway

router = APIRouter()


def plan_builder(principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db)) -> Principal:
    """Finance admin of a self-serve company. Declared before the gateway so a seeded tenant gets the
    stripe-bootstrap answer without its gateway being resolved."""
    require_self_serve(db, principal.tenant_id)
    return principal


@router.get("/api/v1/plans")
def list_plans(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    return plans_payload(db, principal.tenant_id)


@router.post("/api/v1/plans", status_code=201)
def post_plan(body: PlanIn, principal: Principal = Depends(plan_builder), db: Session = Depends(get_db),
              gateway: StripeGateway = Depends(get_gateway)):
    return plan_item(create_plan(db, gateway, principal=principal, body=body))


@router.put("/api/v1/plans/{plan_key}")
def put_plan(plan_key: str, body: PlanIn, principal: Principal = Depends(plan_builder),
             db: Session = Depends(get_db), gateway: StripeGateway = Depends(get_gateway)):
    return plan_item(update_plan(db, gateway, principal=principal, plan_key=plan_key, body=body))
