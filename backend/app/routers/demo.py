import threading
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import demo
from app.clock import get_now
from app.config import settings
from app.database import SessionLocal, get_db
from app.deps import Principal, require_finance_admin
from app.gateways import get_gateway
from app.stripe_gateway import StripeGateway

PROGRESS = demo.DemoProgress()


def require_demo_console() -> None:
    if settings.app_env != "development" or not settings.demo_console:
        raise HTTPException(status_code=404, detail="Not found")


router = APIRouter(prefix="/api/v1/demo", dependencies=[Depends(require_demo_console)])


class InjectBody(BaseModel):
    end_customer_id: str = Field(min_length=1)
    minutes: int = Field(default=20, ge=1, le=10_000)


@router.post("/simulate")
def simulate(principal: Principal = Depends(require_finance_admin)):
    if not PROGRESS.try_start():
        raise HTTPException(status_code=409, detail="A simulation is already running")
    threading.Thread(
        target=demo.simulate_month, args=(SessionLocal,),
        kwargs={"tenant_id": principal.tenant_id, "progress": PROGRESS}, daemon=True).start()
    return PROGRESS.snapshot()


@router.get("/progress")
def progress(_: Principal = Depends(require_finance_admin)):
    return PROGRESS.snapshot()


@router.get("/stripe-sync")
def stripe_sync(principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db),
                gateway: StripeGateway = Depends(get_gateway), now: datetime = Depends(get_now)):
    return {"customers": demo.stripe_sync(db, gateway, tenant_id=principal.tenant_id, now=int(now.timestamp()))}


@router.post("/inject-duplicate")
def inject_duplicate(body: InjectBody, principal: Principal = Depends(require_finance_admin),
                     db: Session = Depends(get_db), gateway: StripeGateway = Depends(get_gateway),
                     now: datetime = Depends(get_now)):
    identifier = demo.inject_duplicate(db, gateway, tenant_id=principal.tenant_id,
                                       end_customer_id=body.end_customer_id, minutes=body.minutes,
                                       actor=principal.actor, now=int(now.timestamp()))
    return {"identifier": identifier, "minutes": body.minutes}


@router.post("/advance-clock")
def advance_clock(principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db),
                  gateway: StripeGateway = Depends(get_gateway), now: datetime = Depends(get_now)):
    target = demo.advance_clock(db, gateway, tenant_id=principal.tenant_id, now=int(now.timestamp()),
                                actor=principal.actor)
    return {"advanced_to": target}
