from dataclasses import replace

from app.stripe_gateway import DuplicateMeterEvent, InvoiceInfo, InvoiceLine, SubscriptionInfo
from tests.factories import ts


class FakeStripeGateway:
    """Deterministic in-memory StripeGateway. Every call is recorded in `self.calls`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.now: int = ts("2026-12-10")
        self.invoices: dict[str, InvoiceInfo] = {}
        self.subscriptions: dict[str, SubscriptionInfo] = {}
        self.fail_next: dict[str, Exception] = {}
        self.meter_events: list[dict] = []
        self.adjustments: list[dict] = []  # meter event cancellations, in order
        self.meters: dict[str, str] = {}
        self.prices: dict[str, str] = {}
        self.products: dict[str, str] = {}  # product id -> name
        self.price_specs: dict[str, dict] = {}  # price id -> the spec it was created with
        self.archived: set[str] = set()  # archived price ids
        self.held: set[str] = set()
        self.quotes: dict[str, dict] = {}  # quote id -> the spec it was created with
        self.alerts: dict[str, dict] = {}  # usage alert id -> its spec and whether it is active
        self.days_until_due: dict[str, int] = {}  # send-invoice invoice id -> days until due (default 30)
        self.idempotent_items: dict[str, str] = {}  # idempotency key -> invoice item id (Stripe replays it)
        self.account: dict = {"id": "acct_test", "name": "Test account", "livemode": False}
        self.account_error: Exception | None = None
        self.access_error: Exception | None = None
        self.portal_configs: list[str] = []
        self.events: list[dict] = []  # Stripe events of this account, in the order they were added
        self._n: dict[str, int] = {}

    def _next(self, prefix: str) -> str:
        self._n[prefix] = self._n.get(prefix, 0) + 1
        return f"{prefix}_{self._n[prefix]}"

    def _record(self, method: str, **kwargs) -> None:
        self.calls.append((method, kwargs))
        exc = self.fail_next.pop(method, None)
        if exc is not None:
            raise exc

    # helpers
    def add_draft_invoice(self, id, customer, quantity, amount_cents, period_start, period_end,
                          billing_reason="subscription_cycle", price_id="price_std",
                          collection_method="charge_automatically", days_until_due=None) -> InvoiceInfo:
        line = InvoiceLine(id=f"il_{id}", price_id=price_id, quantity=quantity, amount_cents=amount_cents,
                           period_start=period_start, period_end=period_end, metadata={})
        inv = InvoiceInfo(id=id, customer=customer, status="draft", billing_reason=billing_reason,
                          total_cents=amount_cents, lines=(line,), card_last4=None,
                          collection_method=collection_method)
        self.invoices[id] = inv
        if days_until_due is not None:
            self.days_until_due[id] = days_until_due
        return inv

    def add_subscription(self, id, customer, price_ids, period_start, period_end,
                         status="active", test_clock=None) -> SubscriptionInfo:
        sub = SubscriptionInfo(id=id, customer=customer, status=status, price_ids=tuple(price_ids),
                               period_start=period_start, period_end=period_end, test_clock=test_clock)
        self.subscriptions[id] = sub
        return sub

    def add_event(self, id, type, created, obj) -> dict:
        event = {"id": id, "object": "event", "type": type, "created": created, "data": {"object": obj}}
        self.events.append(event)
        return event

    # Protocol
    def account_summary(self) -> dict:
        self._record("account_summary")
        if self.account_error is not None:
            raise self.account_error
        return dict(self.account)

    def check_access(self) -> None:
        self._record("check_access")
        if self.access_error is not None:
            raise self.access_error

    def customer_now(self, stripe_customer_id: str) -> int:
        self._record("customer_now", stripe_customer_id=stripe_customer_id)
        return self.now

    def send_meter_event(self, *, event_name, stripe_customer_id, value, identifier, timestamp) -> None:
        self._record("send_meter_event", event_name=event_name, stripe_customer_id=stripe_customer_id,
                     value=value, identifier=identifier, timestamp=timestamp)
        if any(e["identifier"] == identifier for e in self.meter_events):
            raise DuplicateMeterEvent(identifier)  # Stripe rejects a repeated identifier (spike, ruling R-26)
        self.meter_events.append({"event_name": event_name, "stripe_customer_id": stripe_customer_id,
                                  "value": value, "identifier": identifier, "timestamp": timestamp})

    def cancel_meter_event(self, *, event_name, identifier) -> None:
        self._record("cancel_meter_event", event_name=event_name, identifier=identifier)
        self.adjustments.append({"event_name": event_name, "identifier": identifier})

    def meter_event_total(self, *, meter_id, stripe_customer_id, start, end) -> int:
        self._record("meter_event_total", meter_id=meter_id, stripe_customer_id=stripe_customer_id,
                     start=start, end=end)
        start_time = start - start % 60  # same minute alignment as the live gateway
        end_time = end + (-end % 60)
        return sum(e["value"] for e in self.meter_events
                   if e["stripe_customer_id"] == stripe_customer_id and start_time <= e["timestamp"] < end_time
                   and e["identifier"] not in {a["identifier"] for a in self.adjustments})

    def ensure_meter(self, *, event_name, display_name) -> str:
        self._record("ensure_meter", event_name=event_name, display_name=display_name)
        if event_name not in self.meters:
            self.meters[event_name] = self._next("mtr")
        return self.meters[event_name]

    def ensure_product(self, *, product_id, name) -> str:
        self._record("ensure_product", product_id=product_id, name=name)
        self.products[product_id] = name
        return product_id

    def ensure_price(self, *, lookup_key, product_name, spec) -> str:
        """Same reuse rule as the live gateway: by lookup key, and by fingerprint when the spec carries one."""
        self._record("ensure_price", lookup_key=lookup_key, product_name=product_name, spec=spec)
        current = self.prices.get(lookup_key)
        fingerprint = spec.get("fingerprint")
        if current is not None and (fingerprint is None or self.price_specs[current].get("fingerprint") == fingerprint):
            return current
        price_id = self._next("price")
        self.prices[lookup_key] = price_id  # a mismatch transfers the lookup key to the new price
        self.price_specs[price_id] = dict(spec)
        if current is not None:
            self.archived.add(current)  # the stale price is archived
        return price_id

    def archive_price(self, price_id) -> None:
        self._record("archive_price", price_id=price_id)
        self.archived.add(price_id)

    def create_usage_alert(self, *, title, meter_id, stripe_customer_id, threshold) -> str:
        self._record("create_usage_alert", title=title, meter_id=meter_id, stripe_customer_id=stripe_customer_id,
                     threshold=threshold)
        alert_id = self._next("alrt")
        self.alerts[alert_id] = {"threshold": threshold, "customer": stripe_customer_id, "active": True}
        return alert_id

    def create_quote(self, *, customer, price_ids, metered_price_ids, coupon_id, description, idempotency_key) -> str:
        self._record("create_quote", customer=customer, price_ids=price_ids, metered_price_ids=metered_price_ids,
                     coupon_id=coupon_id, description=description, idempotency_key=idempotency_key)
        quote_id = self._next("qt")
        self.quotes[quote_id] = {"customer": customer, "price_ids": price_ids, "metered_price_ids": metered_price_ids,
                                 "coupon_id": coupon_id, "description": description, "finalized": True}
        return quote_id

    def quote_pdf(self, quote_id) -> bytes:
        self._record("quote_pdf", quote_id=quote_id)
        return b"%PDF-1.4 fake"

    def archive_alert(self, alert_id) -> None:
        self._record("archive_alert", alert_id=alert_id)
        self.alerts.get(alert_id, {})["active"] = False

    def create_test_clock(self, *, name, frozen_time) -> str:
        self._record("create_test_clock", name=name, frozen_time=frozen_time)
        return self._next("clock")

    def create_customer(self, *, name, email, metadata, test_clock, payment_method, address=None) -> str:
        self._record("create_customer", name=name, email=email, metadata=metadata,
                     test_clock=test_clock, payment_method=payment_method, address=address)
        return self._next("cus")

    def create_subscription(self, *, customer, price_ids, metered_price_ids, metadata, collection=None) -> SubscriptionInfo:
        self._record("create_subscription", customer=customer, price_ids=price_ids,
                     metered_price_ids=metered_price_ids, metadata=metadata, collection=collection)
        sid = self._next("sub")
        return self.add_subscription(sid, customer, [*price_ids, *metered_price_ids], self.now, self.now + 30 * 86400)

    def get_subscription(self, subscription_id) -> SubscriptionInfo:
        self._record("get_subscription", subscription_id=subscription_id)
        return self.subscriptions[subscription_id]

    def list_managed_subscriptions(self, *, price_ids) -> list[SubscriptionInfo]:
        self._record("list_managed_subscriptions", price_ids=price_ids)
        return [s for s in self.subscriptions.values() if set(s.price_ids) & set(price_ids)]

    def advance_clock(self, *, clock_id, to) -> None:
        self._record("advance_clock", clock_id=clock_id, to=to)
        self.now = to

    def create_coupon(self, *, percent_off, duration, name, idempotency_key) -> str:
        self._record("create_coupon", percent_off=percent_off, duration=duration, name=name,
                     idempotency_key=idempotency_key)
        return self._next("coupon")

    def apply_coupon(self, *, subscription_id, coupon_id) -> None:
        self._record("apply_coupon", subscription_id=subscription_id, coupon_id=coupon_id)

    def schedule_plan_change(self, *, subscription_id, new_price_ids, effective_at, idempotency_key) -> str:
        self._record("schedule_plan_change", subscription_id=subscription_id, new_price_ids=new_price_ids,
                     effective_at=effective_at, idempotency_key=idempotency_key)
        return self._next("sched")

    def get_invoice(self, invoice_id) -> InvoiceInfo:
        self._record("get_invoice", invoice_id=invoice_id)
        return self.invoices[invoice_id]

    def hold_invoice(self, invoice_id) -> None:
        self._record("hold_invoice", invoice_id=invoice_id)
        self.held.add(invoice_id)

    def add_invoice_item(self, *, customer, invoice_id, amount_cents, description, metadata,
                         idempotency_key=None) -> str:
        self._record("add_invoice_item", customer=customer, invoice_id=invoice_id,
                     amount_cents=amount_cents, description=description, metadata=metadata,
                     idempotency_key=idempotency_key)
        if idempotency_key in self.idempotent_items:  # Stripe replays the first response, creates nothing
            return self.idempotent_items[idempotency_key]
        inv = self.invoices[invoice_id]
        item_id = self._next("ii")
        line = InvoiceLine(id=item_id, price_id=None, quantity=1, amount_cents=amount_cents,
                           period_start=inv.lines[0].period_start if inv.lines else 0,
                           period_end=inv.lines[0].period_end if inv.lines else 0, metadata=dict(metadata))
        self.invoices[invoice_id] = replace(inv, lines=(*inv.lines, line), total_cents=inv.total_cents + amount_cents)
        if idempotency_key is not None:
            self.idempotent_items[idempotency_key] = item_id
        return item_id

    def finalize_and_pay(self, invoice_id) -> InvoiceInfo:
        self._record("finalize_and_pay", invoice_id=invoice_id)
        inv = replace(self.invoices[invoice_id], status="paid", card_last4="4242")
        self.invoices[invoice_id] = inv
        return inv

    def finalize_and_send(self, invoice_id) -> InvoiceInfo:
        """Finalize + send (never pay): Stripe leaves the invoice `open` with its hosted page and due date."""
        self._record("finalize_and_send", invoice_id=invoice_id)
        inv = self.invoices[invoice_id]
        if inv.status == "draft":
            days = self.days_until_due.get(invoice_id, 30)
            inv = replace(inv, status="open", hosted_invoice_url=f"https://invoice.stripe.com/i/test_{invoice_id}",
                          due_date=self.now + days * 86400)
            self.invoices[invoice_id] = inv
        return inv

    def create_checkout_session(self, *, price_ids, metered_price_ids, success_url, cancel_url, metadata) -> str:
        self._record("create_checkout_session", price_ids=price_ids, metered_price_ids=metered_price_ids,
                     success_url=success_url, cancel_url=cancel_url, metadata=metadata)
        return f"https://checkout.stripe.com/c/pay/{self._next('cs')}"

    def set_invoice_footer(self, invoice_id, *, footer, custom_fields) -> None:
        self._record("set_invoice_footer", invoice_id=invoice_id, footer=footer, custom_fields=custom_fields)

    def ensure_portal_configuration(self) -> str:
        self._record("ensure_portal_configuration")
        if not self.portal_configs:
            self.portal_configs.append(self._next("bpc"))
        return self.portal_configs[0]

    def create_portal_session(self, *, customer, return_url) -> str:
        self._record("create_portal_session", customer=customer, return_url=return_url)
        self.ensure_portal_configuration()
        return f"https://billing.stripe.com/p/session/test_{self._next('portal')[len('portal_'):]}"

    def list_events_since(self, *, created_gte, types) -> list[dict]:
        """Matching events oldest first: by `created`, then insertion order (the live gateway's reversed listing)."""
        self._record("list_events_since", created_gte=created_gte, types=list(types))
        wanted = set(types)
        return sorted((e for e in self.events if e["created"] >= created_gte and e["type"] in wanted),
                      key=lambda e: e["created"])


def kwargs_of(fake: FakeStripeGateway, method: str) -> dict:
    """The keyword arguments of the last recorded call to `method` (KeyError when it was never called)."""
    for name, kwargs in reversed(fake.calls):
        if name == method:
            return kwargs
    raise KeyError(method)
