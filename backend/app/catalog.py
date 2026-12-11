"""Idempotent Stripe catalog bootstrap and demo-world seed (tenant contact centers on one test clock)."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from app.config import settings
from app.models import EndCustomer, MarginPolicy, PricingPlan
from app.money import Tier, stripe_unit_amount_decimal, tiers_to_json
from app.stripe_gateway import StripeGateway
from app.tenants import ensure_tenant

PLATFORM_FEE_CENTS = 50_000
PLATFORM_LOOKUP_KEY = "mp_platform_fee_v1"


@dataclass(frozen=True)
class PlanSpec:
    plan_key: str
    name: str
    lookup_key: str
    tiers: tuple[Tier, ...]


# Tier prices in micros per minute: Standard 12/10/9 c/min, Premium 18/16/14 c/min.
PLAN_SPECS: dict[str, PlanSpec] = {
    "standard": PlanSpec("standard", "Standard", "mp_minutes_standard_v1",
                         (Tier(10_000, 120_000), Tier(50_000, 100_000), Tier(None, 90_000))),
    "premium": PlanSpec("premium", "Premium", "mp_minutes_premium_v1",
                        (Tier(10_000, 180_000), Tier(50_000, 160_000), Tier(None, 140_000))),
}

# (external_ref, name, country, email, billing address) -- addresses outside India (ruling R-27).
DEMO_CUSTOMERS = (
    ("cc_bluefin", "Bluefin Health", "US", "billing@bluefin.example",
     {"line1": "100 Harbor Way", "city": "Boston", "state": "MA", "postal_code": "02110", "country": "US"}),
    ("cc_lantern", "Lantern Retail", "US", "billing@lantern.example",
     {"line1": "55 Market Street", "city": "Austin", "state": "TX", "postal_code": "78701", "country": "US"}),
    ("cc_northwind", "Northwind Insurance", "GB", "billing@northwind.example",
     {"line1": "12 King Street", "city": "Manchester", "postal_code": "M2 4LQ", "country": "GB"}),
)


def ensure_catalog(db: Session, gateway: StripeGateway, *, tenant_id: str,
                   mode: Literal["shadow", "enforce"] | None = None) -> None:
    event_name = settings.voice_meter_event_name
    meter_id = gateway.ensure_meter(event_name=event_name, display_name="Voice minutes")
    platform_price = gateway.ensure_price(
        lookup_key=PLATFORM_LOOKUP_KEY, product_name="MarginPulse platform fee",
        spec={"type": "licensed", "unit_amount": PLATFORM_FEE_CENTS, "interval": "month"})

    policy = db.get(MarginPolicy, tenant_id)
    if policy is None:
        policy = MarginPolicy(tenant_id=tenant_id, floor_bps=2500, at_risk_band_bps=500, notice_days=14,
                              default_cost_micros_per_min=60_000, min_basis_minutes=500,
                              enforcement_mode=mode or "shadow")
        db.add(policy)
    elif mode is not None:  # an existing policy keeps its mode unless one is requested explicitly
        policy.enforcement_mode = mode
    policy.stripe_meter_id = meter_id

    for spec in PLAN_SPECS.values():
        tiers = tiers_to_json(spec.tiers)
        stripe_tiers = [{"up_to": t.up_to, "unit_amount_decimal": stripe_unit_amount_decimal(t.unit_amount_micros, 1)}
                        for t in spec.tiers]  # "12", "10", "9": the same strings as before micros
        metered_price = gateway.ensure_price(
            lookup_key=spec.lookup_key, product_name=f"Voice minutes ({spec.name})",
            spec={"type": "metered", "meter_event_name": event_name, "tiers": stripe_tiers, "interval": "month"})
        plan = db.get(PricingPlan, (tenant_id, spec.plan_key))
        if plan is None:
            plan = PricingPlan(tenant_id=tenant_id, plan_key=spec.plan_key)
            db.add(plan)
        plan.name = spec.name
        plan.tiers_json = tiers
        plan.platform_fee_cents = PLATFORM_FEE_CENTS
        plan.stripe_platform_price_id = platform_price
        plan.stripe_metered_price_id = metered_price
    ensure_tenant(db, tenant_id, name=settings.demo_company_name if tenant_id == settings.demo_customer_id else None)
    db.commit()


def seed_demo(db: Session, gateway: StripeGateway, *, tenant_id: str, now: int) -> list[EndCustomer]:
    refs = [c[0] for c in DEMO_CUSTOMERS]
    existing = db.query(EndCustomer).filter(EndCustomer.tenant_id == tenant_id,
                                            EndCustomer.external_ref.in_(refs)).first()
    if existing is not None:
        raise ValueError("Demo already seeded; run make demo-reset")
    plan = db.get(PricingPlan, (tenant_id, "standard"))
    if plan is None or not plan.stripe_platform_price_id or not plan.stripe_metered_price_id:
        raise ValueError("Catalog missing; run ensure_catalog first")

    clock_id = gateway.create_test_clock(name=f"marginpulse-demo-{tenant_id}", frozen_time=now)
    customers: list[EndCustomer] = []
    for ref, name, country, email, address in DEMO_CUSTOMERS:
        cus = gateway.create_customer(
            name=name, email=email, metadata={"tenant_id": tenant_id, "external_ref": ref},
            test_clock=clock_id, payment_method="pm_card_visa", address=address)
        sub = gateway.create_subscription(
            customer=cus, price_ids=[plan.stripe_platform_price_id],
            metered_price_ids=[plan.stripe_metered_price_id],
            metadata={"tenant_id": tenant_id, "external_ref": ref})
        customers.append(EndCustomer(
            tenant_id=tenant_id, external_ref=ref, name=name, country=country, plan_key="standard",
            stripe_customer_id=cus, stripe_subscription_id=sub.id, stripe_clock_id=clock_id,
            period_start=sub.period_start, period_end=sub.period_end))
    db.add_all(customers)
    db.commit()
    return customers
