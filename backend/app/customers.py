"""Add a customer to a tenant's own Stripe: net-30 (send_invoice) subscriptions, optionally on a test clock."""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.deps import Principal
from app.models import EndCustomer, PricingPlan
from app.stripe_gateway import StripeGateway


class AddressIn(BaseModel):
    line1: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    postal_code: str | None = Field(default=None, max_length=20)


class AddCustomerIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(max_length=255)
    country: str = Field(pattern=r"^[A-Za-z]{2}$")
    external_ref: str = Field(min_length=1, max_length=100)
    plan_key: str = Field(min_length=1, max_length=30)
    address: AddressIn | None = None
    test_clock: bool = False

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if "@" not in value:
            raise ValueError("Enter a valid email address")
        return value


FEE_PRICE_MISSING = "This plan's fee price is missing in Stripe. Save the plan again."


def fee_price_missing(plan: PricingPlan) -> bool:
    """A plan with a platform fee but no Stripe fee price would subscribe the customer without the fee."""
    return (plan.platform_fee_cents or 0) > 0 and not plan.stripe_platform_price_id


class CustomerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def plan_collection(plan: PricingPlan) -> dict:
    return {"method": plan.collection_method, "days_until_due": plan.days_until_due}


def plan_price_ids(plan: PricingPlan) -> tuple[list[str], list[str]]:
    """(price_ids, metered_price_ids): a plan without a fee price has only the metered one."""
    fee = [plan.stripe_platform_price_id] if plan.stripe_platform_price_id else []
    return fee, [plan.stripe_metered_price_id]


def add_customer(db: Session, gateway: StripeGateway, *, principal: Principal, body: AddCustomerIn,
                 now: datetime) -> EndCustomer:
    tid = principal.tenant_id
    plan = db.get(PricingPlan, (tid, body.plan_key))
    if plan is None:
        raise CustomerError(404, "Plan not found")
    if plan.collection_method != "send_invoice":
        raise CustomerError(409, "This plan charges a card. Send a Checkout link instead.")
    if not plan.stripe_metered_price_id:
        raise CustomerError(409, "This plan is not synced to Stripe yet")
    if fee_price_missing(plan):
        raise CustomerError(409, FEE_PRICE_MISSING)
    if db.scalar(select(EndCustomer.id).where(EndCustomer.tenant_id == tid, EndCustomer.external_ref == body.external_ref)):
        raise CustomerError(409, "A customer with this external reference already exists")

    country = body.country.upper()
    address = {**(body.address.model_dump(exclude_none=True) if body.address else {}), "country": country}
    clock_id = None
    if body.test_clock:
        clock_id = gateway.create_test_clock(name=f"marginpulse-{tid}-{body.external_ref}",
                                             frozen_time=int(now.timestamp()))
    meta = {"tenant_id": tid, "external_ref": body.external_ref}
    customer_id = gateway.create_customer(name=body.name, email=body.email, metadata=meta, test_clock=clock_id,
                                          payment_method=None, address=address)
    fee, metered = plan_price_ids(plan)
    sub = gateway.create_subscription(
        customer=customer_id, price_ids=fee, metered_price_ids=metered, metadata={**meta, "plan_key": plan.plan_key},
        collection={"method": "send_invoice", "days_until_due": plan.days_until_due})
    ec = EndCustomer(
        tenant_id=tid, external_ref=body.external_ref, name=body.name, country=country, plan_key=plan.plan_key,
        stripe_customer_id=customer_id, stripe_subscription_id=sub.id, stripe_clock_id=sub.test_clock or clock_id,
        period_start=sub.period_start, period_end=sub.period_end)
    db.add(ec)
    db.flush()
    record_audit(db, tenant_id=tid, actor=principal.actor, actor_kind=principal.kind, action="customer.added",
                 subject_type="end_customer", subject_id=ec.id,
                 details={"external_ref": body.external_ref, "plan_key": plan.plan_key,
                          "stripe_customer_id": customer_id})
    db.commit()
    return ec
