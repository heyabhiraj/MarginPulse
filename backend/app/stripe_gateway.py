"""Stripe gateway contract. Application code and tests depend on this Protocol, never on `stripe` directly."""

from dataclasses import dataclass
from typing import Protocol

from fastapi import HTTPException

from app.config import settings


@dataclass(frozen=True)
class SubscriptionInfo:
    id: str
    customer: str
    status: str
    price_ids: tuple[str, ...]
    period_start: int
    period_end: int
    test_clock: str | None


@dataclass(frozen=True)
class InvoiceLine:
    id: str
    price_id: str | None
    quantity: int
    amount_cents: int
    period_start: int
    period_end: int
    metadata: dict


@dataclass(frozen=True)
class InvoiceInfo:
    id: str
    customer: str
    status: str
    billing_reason: str
    total_cents: int
    lines: tuple[InvoiceLine, ...]
    card_last4: str | None


class StripeGateway(Protocol):
    def account_summary(self) -> dict: ...  # {"id": str, "livemode": bool}
    def customer_now(self, stripe_customer_id: str) -> int: ...  # test-clock frozen_time or wall clock
    def send_meter_event(self, *, event_name: str, stripe_customer_id: str, value: int, identifier: str, timestamp: int) -> None: ...
    def meter_event_total(self, *, meter_id: str, stripe_customer_id: str, start: int, end: int) -> int: ...
    def ensure_meter(self, *, event_name: str, display_name: str) -> str: ...
    def ensure_price(self, *, lookup_key: str, product_name: str, spec: dict) -> str: ...
    def create_test_clock(self, *, name: str, frozen_time: int) -> str: ...
    def create_customer(self, *, name: str, email: str | None, metadata: dict, test_clock: str | None, payment_method: str | None) -> str: ...
    def create_subscription(self, *, customer: str, price_ids: list[str], metered_price_ids: list[str], metadata: dict) -> SubscriptionInfo: ...
    def get_subscription(self, subscription_id: str) -> SubscriptionInfo: ...
    def list_managed_subscriptions(self, *, price_ids: list[str]) -> list[SubscriptionInfo]: ...
    def advance_clock(self, *, clock_id: str, to: int) -> None: ...
    def create_coupon(self, *, percent_off: int, duration: str, name: str, idempotency_key: str) -> str: ...
    def apply_coupon(self, *, subscription_id: str, coupon_id: str) -> None: ...
    def schedule_plan_change(self, *, subscription_id: str, new_price_ids: list[str], effective_at: int, idempotency_key: str) -> str: ...
    def get_invoice(self, invoice_id: str) -> InvoiceInfo: ...
    def hold_invoice(self, invoice_id: str) -> None: ...
    def add_invoice_item(self, *, customer: str, invoice_id: str, amount_cents: int, description: str, metadata: dict) -> str: ...
    def finalize_and_pay(self, invoice_id: str) -> InvoiceInfo: ...
    def create_checkout_session(self, *, price_ids: list[str], metered_price_ids: list[str], success_url: str, cancel_url: str, metadata: dict) -> str: ...


def get_gateway() -> StripeGateway:
    """FastAPI dependency. Task 6 returns a live gateway; until then it always raises 503."""
    if not settings.stripe_secret_key:
        raise HTTPException(status_code=503, detail="Stripe is not configured")
    raise HTTPException(status_code=503, detail="Stripe gateway not implemented yet")
