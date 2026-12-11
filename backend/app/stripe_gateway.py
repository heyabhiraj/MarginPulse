"""Stripe gateway contract and its live implementation.

Application code and tests depend on the `StripeGateway` Protocol, never on `stripe` directly; this is the only
module that imports `stripe`. Field paths follow the 2025-11-17.clover API shapes confirmed in docs/spike-notes.md.
"""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import stripe

from app.config import settings

log = logging.getLogger(__name__)


class InvalidStripeKey(Exception):
    """Stripe rejected the key (AuthenticationError)."""


class AccountUnavailable(Exception):
    """The key is valid but can't read the account (restricted key, PermissionError)."""


class DuplicateMeterEvent(Exception):
    """Stripe already holds a meter event with this identifier (ruling R-26: the earlier send succeeded)."""


class MeterEventNotCancellable(Exception):
    """Stripe refused a meter event cancel (InvalidRequestError): older than 24 hours, already cancelled or unknown."""


# Event types a self-serve tenant's worker pulls (self-serve spec §3). Stripe accepts at most 20 per call (spike T0 Q6).
PULLED_EVENT_TYPES = (
    "invoice.created", "invoice.paid", "invoice.payment_succeeded", "invoice.payment_failed", "invoice.finalized",
    "checkout.session.completed",
    "customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted",
    "billing.alert.triggered",
)


def is_stripe_error(exc: BaseException) -> bool:
    """True for errors Stripe (or this gateway, on Stripe's behalf) raised; their text may echo request data."""
    return isinstance(exc, (stripe.StripeError, InvalidStripeKey, AccountUnavailable, DuplicateMeterEvent,
                            MeterEventNotCancellable))


def is_key_rejected(exc: BaseException) -> bool:
    """True when Stripe refused the key itself (revoked or rolled key, or a restricted key missing a permission).
    Its message echoes the masked key ("sk_test_****…"), so callers store the exception type only."""
    return isinstance(exc, (stripe.AuthenticationError, stripe.PermissionError, InvalidStripeKey, AccountUnavailable))


def is_transient_stripe_error(exc: BaseException) -> bool:
    """True when Stripe couldn't answer right now (network, rate limit, 5xx): retry later, never give up on the work."""
    return isinstance(exc, (stripe.APIConnectionError, stripe.RateLimitError, stripe.APIError))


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
    collection_method: str = "charge_automatically"  # | "send_invoice" (net-N plans, self-serve G)
    hosted_invoice_url: str | None = None  # set by Stripe only once the invoice is finalized (spike T0 Q7)
    due_date: int | None = None  # send-invoice invoices only


class StripeGateway(Protocol):
    def account_summary(self) -> dict: ...  # {"id": str, "name": str | None, "livemode": bool}
    def check_access(self) -> None: ...  # cheap authenticated read; raises InvalidStripeKey / AccountUnavailable
    def customer_now(self, stripe_customer_id: str) -> int: ...  # test-clock frozen_time or wall clock
    def send_meter_event(self, *, event_name: str, stripe_customer_id: str, value: int, identifier: str, timestamp: int) -> None: ...  # raises DuplicateMeterEvent
    def cancel_meter_event(self, *, event_name: str, identifier: str) -> None: ...  # meter event adjustment, within 24 h
    def meter_event_total(self, *, meter_id: str, stripe_customer_id: str, start: int, end: int) -> int: ...
    def ensure_meter(self, *, event_name: str, display_name: str) -> str: ...
    def ensure_product(self, *, product_id: str, name: str) -> str: ...
    def ensure_price(self, *, lookup_key: str, product_name: str, spec: dict) -> str: ...
    def archive_price(self, price_id: str) -> None: ...
    def create_usage_alert(self, *, title: str, meter_id: str, stripe_customer_id: str, threshold: int) -> str: ...
    def archive_alert(self, alert_id: str) -> None: ...
    def create_quote(self, *, customer: str, price_ids: list[str], metered_price_ids: list[str], coupon_id: str | None, description: str, idempotency_key: str) -> str: ...
    def quote_pdf(self, quote_id: str) -> bytes: ...
    def create_test_clock(self, *, name: str, frozen_time: int) -> str: ...
    def create_customer(self, *, name: str, email: str | None, metadata: dict, test_clock: str | None, payment_method: str | None, address: dict | None = None) -> str: ...
    def create_subscription(self, *, customer: str, price_ids: list[str], metered_price_ids: list[str], metadata: dict, collection: dict | None = None) -> SubscriptionInfo: ...
    def get_subscription(self, subscription_id: str) -> SubscriptionInfo: ...
    def list_managed_subscriptions(self, *, price_ids: list[str]) -> list[SubscriptionInfo]: ...
    def advance_clock(self, *, clock_id: str, to: int) -> None: ...
    def create_coupon(self, *, percent_off: int, duration: str, name: str, idempotency_key: str) -> str: ...
    def apply_coupon(self, *, subscription_id: str, coupon_id: str) -> None: ...
    def schedule_plan_change(self, *, subscription_id: str, new_price_ids: list[str], effective_at: int, idempotency_key: str) -> str: ...
    def get_invoice(self, invoice_id: str) -> InvoiceInfo: ...
    def hold_invoice(self, invoice_id: str) -> None: ...
    def add_invoice_item(self, *, customer: str, invoice_id: str, amount_cents: int, description: str, metadata: dict, idempotency_key: str) -> str: ...
    def finalize_and_pay(self, invoice_id: str) -> InvoiceInfo: ...
    def finalize_and_send(self, invoice_id: str) -> InvoiceInfo: ...
    def create_checkout_session(self, *, price_ids: list[str], metered_price_ids: list[str], success_url: str, cancel_url: str, metadata: dict) -> str: ...
    def set_invoice_footer(self, invoice_id: str, *, footer: str, custom_fields: list[dict]) -> None: ...  # draft only
    def ensure_portal_configuration(self) -> str: ...  # list first; create the default only if none exists
    def create_portal_session(self, *, customer: str, return_url: str) -> str: ...
    def list_events_since(self, *, created_gte: int, types: Sequence[str]) -> list[dict]: ...  # oldest first




# --- live implementation ----------------------------------------------------------------------------------

DUPLICATE_IDENTIFIER = "already exists with identifier"


def _id(value) -> str | None:
    """A Stripe reference that may be an id string or an expanded object."""
    if value is None or isinstance(value, str):
        return value
    return value["id"]


def _items(price_ids: list[str], metered_price_ids: list[str]) -> list[dict]:
    """Subscription / Checkout items: licensed prices get quantity 1, metered prices never carry a quantity."""
    metered = set(metered_price_ids)
    ordered = dict.fromkeys([*price_ids, *metered_price_ids])
    return [{"price": p} if p in metered else {"price": p, "quantity": 1} for p in ordered]


def _is_metered(item) -> bool:
    return ((item["price"].get("recurring") or {}).get("usage_type")) == "metered"


def _subscription(sub) -> SubscriptionInfo:
    """Basil+ shape: periods live on items only; report the metered item's period (fallback: first item)."""
    items = sub["items"]["data"]
    anchor = next((i for i in items if _is_metered(i)), items[0])
    return SubscriptionInfo(
        id=sub["id"], customer=_id(sub["customer"]), status=sub["status"],
        price_ids=tuple(_id(i["price"]) for i in items),
        period_start=int(anchor["current_period_start"]), period_end=int(anchor["current_period_end"]),
        test_clock=_id(sub.get("test_clock")))


def _line(line) -> InvoiceLine:
    """Price id at `pricing.price_details.price`; each line has its own period (usage = past, licensed = next)."""
    details = (line.get("pricing") or {}).get("price_details") or {}
    period = line.get("period") or {}
    return InvoiceLine(
        id=line["id"], price_id=_id(details.get("price")), quantity=int(line.get("quantity") or 0),
        amount_cents=int(line["amount"]), period_start=int(period.get("start") or 0),
        period_end=int(period.get("end") or 0), metadata=dict(line.get("metadata") or {}))


def _phase_discounts(phase) -> list[dict]:
    """Re-send a schedule phase's discounts by reference (coupon, existing discount or promotion code)."""
    kept = []
    for d in phase.get("discounts") or []:
        for key in ("discount", "coupon", "promotion_code"):
            if d.get(key):
                kept.append({key: _id(d[key])})
                break
    return kept


class LiveStripeGateway:
    """`StripeGateway` backed by `stripe.StripeClient` (stripe-python 14, API 2025-11-17.clover)."""

    def __init__(self, api_key: str, api_version: str | None) -> None:
        self._livemode = api_key.startswith(("sk_live_", "rk_live_"))
        self._client = stripe.StripeClient(api_key, stripe_version=api_version or None)
        self._v1 = self._client.v1

    # account / time
    def account_summary(self) -> dict:
        try:
            account = self._v1.accounts.retrieve_current()
        except stripe.AuthenticationError:
            raise InvalidStripeKey() from None
        except stripe.PermissionError:
            raise AccountUnavailable() from None
        name = ((account.get("business_profile") or {}).get("name")
                or ((account.get("settings") or {}).get("dashboard") or {}).get("display_name"))
        return {"id": account["id"], "name": name, "livemode": self._livemode}

    def check_access(self) -> None:
        try:
            self._client.v1.billing.meters.list({"limit": 1})
        except stripe.AuthenticationError:
            raise InvalidStripeKey() from None
        except stripe.PermissionError:
            raise AccountUnavailable() from None

    def customer_now(self, stripe_customer_id: str) -> int:
        clock = self._v1.customers.retrieve(stripe_customer_id).get("test_clock")
        if clock is None:
            return int(time.time())
        if isinstance(clock, str):
            clock = self._v1.test_helpers.test_clocks.retrieve(clock)
        return int(clock["frozen_time"])

    # meters
    def send_meter_event(self, *, event_name: str, stripe_customer_id: str, value: int, identifier: str,
                         timestamp: int) -> None:
        try:
            self._v1.billing.meter_events.create({
                "event_name": event_name,
                "payload": {"stripe_customer_id": stripe_customer_id, "value": str(int(value))},
                "identifier": identifier,
                "timestamp": int(timestamp),
            })
        except stripe.InvalidRequestError as exc:
            if DUPLICATE_IDENTIFIER in str(exc).lower():
                raise DuplicateMeterEvent(identifier) from exc
            raise

    def cancel_meter_event(self, *, event_name: str, identifier: str) -> None:
        try:
            self._v1.billing.meter_event_adjustments.create({
                "event_name": event_name, "type": "cancel", "cancel": {"identifier": identifier}})
        except stripe.InvalidRequestError:
            raise MeterEventNotCancellable(identifier) from None

    def meter_event_total(self, *, meter_id: str, stripe_customer_id: str, start: int, end: int) -> int:
        """Stripe requires a minute-aligned window: start is floored and end ceiled to the minute."""
        start_time = start - start % 60
        end_time = end + (-end % 60)
        summaries = self._v1.billing.meters.event_summaries.list(meter_id, {
            "customer": stripe_customer_id, "start_time": start_time, "end_time": end_time})
        return int(sum(s["aggregated_value"] for s in summaries["data"]))

    def ensure_meter(self, *, event_name: str, display_name: str) -> str:
        meters = self._v1.billing.meters.list({"status": "active", "limit": 100})["data"]
        found = next((m for m in meters if m["event_name"] == event_name), None)
        if found is not None:
            return found["id"]
        return self._v1.billing.meters.create({
            "display_name": display_name, "event_name": event_name,
            "default_aggregation": {"formula": "sum"},
            "customer_mapping": {"event_payload_key": "stripe_customer_id", "type": "by_id"},
            "value_settings": {"event_payload_key": "value"},
        })["id"]

    # catalog
    def ensure_product(self, *, product_id: str, name: str) -> str:
        """The Product with our own id: created when missing; renamed / reactivated when it differs."""
        try:
            product = self._v1.products.retrieve(product_id)
        except stripe.InvalidRequestError as exc:
            if getattr(exc, "code", None) != "resource_missing":
                raise
            return self._v1.products.create({"id": product_id, "name": name})["id"]
        if product.get("name") != name or not product.get("active", True):
            self._v1.products.update(product_id, {"name": name, "active": True})
        return product["id"]

    def ensure_price(self, *, lookup_key: str, product_name: str, spec: dict) -> str:
        """`spec`: {"type": "licensed", "unit_amount", "interval"} or
        {"type": "metered", "meter_event_name", "tiers": [{"up_to", "unit_amount_decimal"}], "interval"}
        (`unit_amount_decimal`: cents per meter unit as text, from `money.stripe_unit_amount_decimal`).
        An optional `spec["product"]` attaches the price to that Product instead of creating one from `product_name`.

        Without `spec["fingerprint"]` (Aurva's bootstrap) any active price holding the lookup key is reused. With one,
        it is reused only when its `metadata.mp_fingerprint` matches; otherwise a new price takes the lookup key over
        (`transfer_lookup_key`, sent with every fingerprinted create) and the stale active one, left by an attempt that
        was never committed, is archived."""
        fingerprint = spec.get("fingerprint")
        existing = self._v1.prices.list({"lookup_keys": [lookup_key], "active": True, "limit": 1})["data"]
        stale = None
        if existing:
            if fingerprint is None or (existing[0].get("metadata") or {}).get("mp_fingerprint") == fingerprint:
                return existing[0]["id"]
            stale = existing[0]["id"]
        params = {"currency": "usd", "lookup_key": lookup_key, "recurring": {"interval": spec["interval"]}}
        if spec.get("product"):
            params["product"] = spec["product"]
        else:
            params["product_data"] = {"name": product_name}
        if spec["type"] == "metered":
            meter_id = self.ensure_meter(event_name=spec["meter_event_name"], display_name=spec["meter_event_name"])
            params["recurring"].update(usage_type="metered", meter=meter_id)
            params.update(billing_scheme="tiered", tiers_mode="graduated", tiers=[
                {"up_to": "inf" if t["up_to"] is None else t["up_to"],
                 "unit_amount_decimal": t["unit_amount_decimal"]}
                for t in spec["tiers"]])
        else:
            params["unit_amount"] = spec["unit_amount"]
        if fingerprint is not None:
            # Ruling S-6: always take the key over. A holder archived in the dashboard (or left by a DB reset against
            # the same account) is invisible to the active-only list above; with no holder this is a no-op.
            params["metadata"] = {"mp_fingerprint": fingerprint}
            params["transfer_lookup_key"] = True
        price_id = self._v1.prices.create(params)["id"]
        if stale is not None:
            try:  # best effort: the stale price no longer holds the lookup key, so nothing will pick it again
                self.archive_price(stale)
            except stripe.StripeError as exc:
                log.warning("Stale price %s could not be archived (%s)", stale, type(exc).__name__)
        return price_id

    def archive_price(self, price_id: str) -> None:
        """Archived prices keep billing existing subscriptions; they just can't be used for new ones."""
        self._v1.prices.update(price_id, {"active": False})

    def create_usage_alert(self, *, title: str, meter_id: str, stripe_customer_id: str, threshold: int) -> str:
        """One-time usage-threshold alert for one customer; active on create (spike T0 Q3)."""
        return self._v1.billing.alerts.create({
            "title": title, "alert_type": "usage_threshold",
            "usage_threshold": {"gte": threshold, "meter": meter_id, "recurrence": "one_time",
                                "filters": [{"type": "customer", "customer": stripe_customer_id}]},
        })["id"]

    def archive_alert(self, alert_id: str) -> None:
        self._v1.billing.alerts.archive(alert_id)

    def create_quote(self, *, customer: str, price_ids: list[str], metered_price_ids: list[str],
                     coupon_id: str | None, description: str, idempotency_key: str) -> str:
        """A finalized quote: flat prices at quantity 1, metered prices without one, the coupon when given (spike T0 Q4)."""
        params: dict = {"customer": customer, "description": description[:500],
                        "line_items": [{"price": p, "quantity": 1} for p in price_ids]
                                      + [{"price": p} for p in metered_price_ids]}
        if coupon_id:
            params["discounts"] = [{"coupon": coupon_id}]
        quote_id = self._v1.quotes.create(params, {"idempotency_key": f"mp-quote-{idempotency_key}"})["id"]
        self._v1.quotes.finalize_quote(quote_id)
        return quote_id

    def quote_pdf(self, quote_id: str) -> bytes:
        """The quote PDF; the first call can fail transiently, so it is tried twice (spike T0 Q4)."""
        try:
            return self._v1.quotes.pdf(quote_id).io.read()
        except stripe.APIError:
            return self._v1.quotes.pdf(quote_id).io.read()

    # customers, clocks, subscriptions
    def create_test_clock(self, *, name: str, frozen_time: int) -> str:
        return self._v1.test_helpers.test_clocks.create({"frozen_time": frozen_time, "name": name})["id"]

    def advance_clock(self, *, clock_id: str, to: int) -> None:
        """Starts the advance; Stripe finishes it asynchronously (clock status `advancing` → `ready`)."""
        self._v1.test_helpers.test_clocks.advance(clock_id, {"frozen_time": to})

    def create_customer(self, *, name: str, email: str | None, metadata: dict, test_clock: str | None,
                        payment_method: str | None, address: dict | None = None) -> str:
        """Name + address are required for subscriptions on the Indian-entity sandbox (ruling R-27)."""
        params: dict = {"name": name, "metadata": metadata}
        for key, value in (("email", email), ("address", address), ("test_clock", test_clock)):
            if value:
                params[key] = value
        customer_id = self._v1.customers.create(params)["id"]
        if payment_method:
            pm = self._v1.payment_methods.attach(payment_method, {"customer": customer_id})
            self._v1.customers.update(customer_id, {"invoice_settings": {"default_payment_method": pm["id"]}})
        return customer_id

    def create_subscription(self, *, customer: str, price_ids: list[str], metered_price_ids: list[str],
                            metadata: dict, collection: dict | None = None) -> SubscriptionInfo:
        """Charge merchant-initiated with the customer's card, else the first invoice stays unconfirmed (spike).

        `collection` {"method": "send_invoice", "days_until_due": n}: bill by invoice, no card involved.
        """
        if collection and collection.get("method") == "send_invoice":
            return _subscription(self._v1.subscriptions.create({
                "customer": customer, "items": _items(price_ids, metered_price_ids), "metadata": metadata,
                "collection_method": "send_invoice", "days_until_due": int(collection["days_until_due"])}))
        card = (self._v1.customers.retrieve(customer).get("invoice_settings") or {}).get("default_payment_method")
        params: dict = {"customer": customer, "items": _items(price_ids, metered_price_ids), "metadata": metadata,
                        "off_session": True}
        if card:
            params["default_payment_method"] = _id(card)
        return _subscription(self._v1.subscriptions.create(params))

    def get_subscription(self, subscription_id: str) -> SubscriptionInfo:
        return _subscription(self._v1.subscriptions.retrieve(subscription_id))

    def list_managed_subscriptions(self, *, price_ids: list[str]) -> list[SubscriptionInfo]:
        """Non-canceled subscriptions on any of `price_ids` (Stripe omits test-clock subscriptions here)."""
        found: dict[str, SubscriptionInfo] = {}
        for price_id in dict.fromkeys(price_ids):
            for sub in self._v1.subscriptions.list({"price": price_id, "limit": 100}).auto_paging_iter():
                found.setdefault(sub["id"], _subscription(sub))
        return list(found.values())

    # deals
    def create_coupon(self, *, percent_off: int, duration: str, name: str, idempotency_key: str) -> str:
        return self._v1.coupons.create(
            {"percent_off": percent_off, "duration": duration, "name": name[:40]},
            {"idempotency_key": f"mp-coupon-{idempotency_key}"})["id"]

    def apply_coupon(self, *, subscription_id: str, coupon_id: str) -> None:
        self._v1.subscriptions.update(subscription_id, {"discounts": [{"coupon": coupon_id}]})

    def schedule_plan_change(self, *, subscription_id: str, new_price_ids: list[str], effective_at: int,
                             idempotency_key: str) -> str:
        """Keep the current phase (items + discounts) until `effective_at`, then the new prices, then release.

        The new phase carries no discount: R1 evaluates a reprice at 0% off.
        """
        sub = self._v1.subscriptions.retrieve(subscription_id)
        schedule_id = _id(sub.get("schedule"))
        if schedule_id is None:
            schedule = self._v1.subscription_schedules.create(
                {"from_subscription": subscription_id}, {"idempotency_key": f"mp-schedule-{idempotency_key}"})
        else:
            schedule = self._v1.subscription_schedules.retrieve(schedule_id)
        start = (schedule.get("current_phase") or {}).get("start_date")
        phase = next((p for p in schedule["phases"] if p["start_date"] == start), schedule["phases"][0])
        current_items = [{"price": _id(i["price"])} if _is_metered(i) else
                         {"price": _id(i["price"]), "quantity": i.get("quantity") or 1}
                         for i in sub["items"]["data"]]
        metered = [p for p in new_price_ids
                   if (self._v1.prices.retrieve(p).get("recurring") or {}).get("usage_type") == "metered"]
        self._v1.subscription_schedules.update(schedule["id"], {
            "end_behavior": "release",
            "proration_behavior": "none",
            "phases": [
                {"items": current_items, "start_date": phase["start_date"], "end_date": effective_at,
                 "discounts": _phase_discounts(phase)},
                {"items": _items(new_price_ids, metered), "duration": {"interval": "month", "interval_count": 1}},
            ],
        })
        return schedule["id"]

    # invoices
    def get_invoice(self, invoice_id: str) -> InvoiceInfo:
        inv = self._v1.invoices.retrieve(invoice_id)
        lines = inv["lines"]["data"]
        if inv["lines"].get("has_more"):
            lines = list(self._v1.invoices.line_items.list(invoice_id, {"limit": 100}).auto_paging_iter())
        return InvoiceInfo(
            id=inv["id"], customer=_id(inv["customer"]), status=inv["status"],
            billing_reason=inv.get("billing_reason") or "", total_cents=int(inv["total"]),
            lines=tuple(_line(line) for line in lines),
            card_last4=self._card_last4(invoice_id) if inv["status"] == "paid" else None,
            collection_method=inv.get("collection_method") or "charge_automatically",
            hosted_invoice_url=inv.get("hosted_invoice_url") or None,
            due_date=int(inv["due_date"]) if inv.get("due_date") else None)

    def _card_last4(self, invoice_id: str) -> str | None:
        """invoice payments → payment_intent.latest_charge → charge card last4 (no `invoice.charge` on Basil+)."""
        try:
            payments = self._v1.invoice_payments.list(
                {"invoice": invoice_id, "expand": ["data.payment.payment_intent"]})
            for payment in payments["data"]:
                if payment.get("status", "paid") != "paid":
                    continue
                intent = (payment.get("payment") or {}).get("payment_intent")
                charge_id = _id(intent.get("latest_charge")) if isinstance(intent, dict) else None
                if charge_id:
                    card = (self._v1.charges.retrieve(charge_id).get("payment_method_details") or {}).get("card")
                    if card and card.get("last4"):
                        return card["last4"]
        except stripe.StripeError as exc:
            log.warning("Card last4 unavailable for invoice %s: %s", invoice_id, exc)
        return None

    def hold_invoice(self, invoice_id: str) -> None:
        self._v1.invoices.update(invoice_id, {"auto_advance": False})

    def add_invoice_item(self, *, customer: str, invoice_id: str, amount_cents: int, description: str,
                         metadata: dict, idempotency_key: str) -> str:
        """Stripe returns the first item again for a repeated key (24 h), so a duplicate request adds nothing."""
        return self._v1.invoice_items.create({
            "customer": customer, "invoice": invoice_id, "amount": amount_cents, "currency": "usd",
            "description": description, "metadata": metadata},
            {"idempotency_key": f"mp-correction-{idempotency_key}"})["id"]

    def finalize_and_pay(self, invoice_id: str) -> InvoiceInfo:
        """Finalize only a draft (keeping auto_advance off), pay unless already paid (R-17: tolerate retries)."""
        status = self._v1.invoices.retrieve(invoice_id)["status"]
        if status == "draft":
            status = self._v1.invoices.finalize_invoice(invoice_id, {"auto_advance": False})["status"]
        if status != "paid":
            self._v1.invoices.pay(invoice_id)
        return self.get_invoice(invoice_id)

    def finalize_and_send(self, invoice_id: str) -> InvoiceInfo:
        """Net-N plans (self-serve G): finalize a draft (auto_advance stays off), then have Stripe email the hosted
        invoice page; never `pay`. Only an `open` invoice is sent (a $0 invoice is `paid` once finalized). The send
        carries a per-invoice idempotency key, so a retry within 24 h replays the first send instead of emailing again.
        """
        status = self._v1.invoices.retrieve(invoice_id)["status"]
        if status == "draft":
            status = self._v1.invoices.finalize_invoice(invoice_id, {"auto_advance": False})["status"]
        if status == "open":
            self._v1.invoices.send_invoice(invoice_id, {}, {"idempotency_key": f"mp-send-{invoice_id}"})
        return self.get_invoice(invoice_id)

    # onboarding
    def create_checkout_session(self, *, price_ids: list[str], metered_price_ids: list[str], success_url: str,
                                cancel_url: str, metadata: dict) -> str:
        """Billing address + business name are collected for the Indian-entity export rule (ruling R-27)."""
        return self._v1.checkout.sessions.create({
            "mode": "subscription", "line_items": _items(price_ids, metered_price_ids),
            "success_url": success_url, "cancel_url": cancel_url, "metadata": metadata,
            "billing_address_collection": "required",
            "name_collection": {"business": {"enabled": True}},
        })["url"]

    def set_invoice_footer(self, invoice_id: str, *, footer: str, custom_fields: list[dict]) -> None:
        """Footer + custom fields on a DRAFT invoice; they survive finalize (spike T0 Q7). auto_advance stays off."""
        self._v1.invoices.update(invoice_id, {"auto_advance": False, "footer": footer,
                                              "custom_fields": custom_fields})

    def ensure_portal_configuration(self) -> str:
        """A fresh account has no portal configuration (spike T0 Q5): reuse one if present, else create the default."""
        existing = self._v1.billing_portal.configurations.list({"limit": 1})["data"]
        if existing:
            return existing[0]["id"]
        return self._v1.billing_portal.configurations.create({
            "features": {"invoice_history": {"enabled": True}, "payment_method_update": {"enabled": True}},
            "business_profile": {"headline": "Manage your billing"},
        })["id"]

    def create_portal_session(self, *, customer: str, return_url: str) -> str:
        return self._v1.billing_portal.sessions.create({
            "customer": customer, "return_url": return_url,
            "configuration": self.ensure_portal_configuration()})["url"]

    # events
    def list_events_since(self, *, created_gte: int, types: Sequence[str]) -> list[dict]:
        """Every event of `types` created at or after `created_gte`, oldest first.

        Stripe lists events newest first and pages to older ones with `starting_after` (spike T0 Q6), so all pages
        are collected and the whole list is reversed. Pulled events carry the account's default API version, not the
        pinned one (spike T0 Q3): callers read only ids, `customer`, `metadata` and alert fields from them.
        """
        params: dict = {"created": {"gte": int(created_gte)}, "types": list(types), "limit": 100}
        collected: list = []
        while True:
            page = self._v1.events.list(params)
            data = list(page["data"])
            collected.extend(data)
            if not page.get("has_more") or not data:
                break
            params = {**params, "starting_after": data[-1]["id"]}
        return collected[::-1]


@lru_cache(maxsize=64)
def _live_gateway(api_key: str, api_version: str | None) -> LiveStripeGateway:
    """One client per key/version so HTTP connections are reused across requests (one per connected company)."""
    return LiveStripeGateway(api_key, api_version)


def build_gateway(api_key: str) -> StripeGateway:
    """The live gateway for one Stripe key at the pinned API version. Tests replace this seam."""
    return _live_gateway(api_key, settings.stripe_api_version)


def platform_gateway() -> StripeGateway | None:
    """The gateway on the platform key (`STRIPE_SECRET_KEY`), or None when it isn't configured.

    Per-tenant resolution lives in `app.gateways`; this is only for seeded tenants, the webhook and the worker.
    """
    if not settings.stripe_secret_key:
        return None
    return build_gateway(settings.stripe_secret_key)
