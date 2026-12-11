from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.clock import get_now
from app.connection import connect_stripe, connection_status, disconnect_stripe
from app.database import get_db
from app.deps import Principal, require_finance_admin, require_session

router = APIRouter()


class ConnectBody(BaseModel):
    api_key: str = Field(min_length=1, max_length=300, repr=False)
    account_label: str | None = Field(default=None, max_length=100)


@router.put("/api/v1/stripe/connection")
def put_connection(body: ConnectBody, principal: Principal = Depends(require_finance_admin),
                   db: Session = Depends(get_db), now: datetime = Depends(get_now)):
    return connect_stripe(db, principal=principal, api_key=body.api_key, account_label=body.account_label, now=now)


@router.get("/api/v1/stripe/connection")
def get_connection(principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    return connection_status(db, principal.tenant_id)


@router.delete("/api/v1/stripe/connection")
def delete_connection(principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db)):
    disconnect_stripe(db, principal=principal)
    return {"connected": False}
