from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy.orm import Session

from app.accounts import EmailTaken, add_member, list_members, register_company
from app.clock import get_now
from app.database import get_db
from app.deps import Principal, require_finance_admin, require_session

router = APIRouter()


def _check_email(value: str) -> str:
    value = value.strip()
    if "@" not in value[1:-1]:
        raise ValueError("Enter a valid email address")
    return value


class RegisterBody(BaseModel):
    company_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=10, max_length=128)

    _email = field_validator("email")(_check_email)


class TeamBody(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    role: Literal["finance_admin", "deal_desk"]

    _email = field_validator("email")(_check_email)


@router.post("/api/v1/auth/register")
def register(body: RegisterBody, db: Session = Depends(get_db), now=Depends(get_now)):
    from app.main import login_response  # main imports this module

    try:
        user = register_company(db, company_name=body.company_name, email=body.email, password=body.password, now=now)
    except EmailTaken as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return login_response(user)


@router.post("/api/v1/team", status_code=201)
def add_team_member(body: TeamBody, response: Response, principal: Principal = Depends(require_finance_admin),
                    db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"  # the body carries a one-time temporary password
    try:
        user, password = add_member(db, principal=principal, email=body.email, role=body.role)
    except EmailTaken as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"email": user.email, "role": user.role, "temporary_password": password}


@router.get("/api/v1/team")
def team(principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    return {"members": [{"email": u.email, "role": u.role, "created_at": u.created_at.isoformat()}
                        for u in list_members(db, principal.tenant_id)]}
