"""Throwaway Stripe sandbox spike: meter + graduated metered price + test clock +
held draft renewal invoice + negative invoice item + finalize + pay.

Run: cd backend && ../.venv/bin/python -m scripts.spike_stripe_cycle
Key: STRIPE_SECRET_KEY from the environment or repo-root .env (test mode only; never printed).
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import stripe

ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
METER_EVENT_NAME = "spike_voice_minutes"
LICENSED_LOOKUP = "spike_platform_fee_500"
METERED_LOOKUP = "spike_voice_minutes_graduated"
TENANT = int(time.time())


def load_key() -> str:
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not key and ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            line = line.strip()
            if line.startswith("STRIPE_SECRET_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        sys.exit("STRIPE_SECRET_KEY not set — add your sandbox key (sk_test_…) to .env")
    if not (key.startswith("sk_test_") or key.startswith("rk_test_")):
        sys.exit("Refusing to run: STRIPE_SECRET_KEY must be a test-mode key (sk_test_… or rk_test_…)")
    return key


def dump(label: str, obj) -> None:
    data = obj.to_dict() if hasattr(obj, "to_dict") else obj
    print(f"--- {label}")
    print(json.dumps(data, indent=2, default=str))


def poll(fn, ok, timeout: int, interval: float = 3.0):
    start = time.time()
    while True:
        value = fn()
        if ok(value):
            return value, time.time() - start
        if time.time() - start > timeout:
            raise TimeoutError(f"timed out after {timeout}s; last value: {value!r}")
        time.sleep(interval)


def main() -> None:
    client = stripe.StripeClient(load_key())
    v1 = client.v1
    print("stripe.api_version =", stripe.api_version)

    # --- meter (find or create by event_name) ---
    meter = next((m for m in v1.billing.meters.list({"limit": 100, "status": "active"}).data
                  if m.event_name == METER_EVENT_NAME), None)
    if meter is None:
        meter = v1.billing.meters.create({
            "display_name": "Spike voice minutes",
            "event_name": METER_EVENT_NAME,
            "default_aggregation": {"formula": "sum"},
            "customer_mapping": {"event_payload_key": "stripe_customer_id", "type": "by_id"},
            "value_settings": {"event_payload_key": "value"},
        })
    print("meter", meter.id, meter.event_name)

    # --- prices (find or create by lookup key) ---
    def find_price(lookup):
        res = v1.prices.list({"lookup_keys": [lookup], "active": True, "limit": 1})
        return res.data[0] if res.data else None

    licensed = find_price(LICENSED_LOOKUP)
    if licensed is None:
        licensed = v1.prices.create({
            "currency": "usd", "unit_amount": 50000, "lookup_key": LICENSED_LOOKUP,
            "recurring": {"interval": "month"},
            "product_data": {"name": "Spike platform fee"},
        })
    metered = find_price(METERED_LOOKUP)
    if metered is None:
        metered = v1.prices.create({
            "currency": "usd", "lookup_key": METERED_LOOKUP,
            "recurring": {"interval": "month", "usage_type": "metered", "meter": meter.id},
            "billing_scheme": "tiered", "tiers_mode": "graduated",
            "tiers": [
                {"up_to": 1000, "unit_amount_decimal": "12"},
                {"up_to": 5000, "unit_amount_decimal": "10"},
                {"up_to": "inf", "unit_amount_decimal": "9"},
            ],
            "product_data": {"name": "Spike voice minutes"},
        })
    print("licensed price", licensed.id, "| metered price", metered.id)

    # --- test clock, customer, subscription ---
    clock = v1.test_helpers.test_clocks.create({"frozen_time": int(time.time()),
                                                "name": f"spike-{TENANT}"})
    print("test clock", clock.id, "frozen_time", clock.frozen_time)
    customer = v1.customers.create({"name": f"Spike Customer {TENANT}",
                                    "email": f"spike-{TENANT}@example.com",
                                    # Indian-entity accounts: export charges need name + address
                                    "address": {"line1": "510 Townsend St", "city": "San Francisco",
                                                "state": "CA", "postal_code": "94103", "country": "US"},
                                    "test_clock": clock.id})
    pm = v1.payment_methods.attach("pm_card_visa", {"customer": customer.id})
    v1.customers.update(customer.id, {"invoice_settings": {"default_payment_method": pm.id}})
    print("customer", customer.id, "pm", pm.id)
    sub = v1.subscriptions.create({
        "customer": customer.id,
        "default_payment_method": pm.id,
        "off_session": True,  # merchant-initiated: without it the first charge is left unconfirmed
        "items": [{"price": licensed.id}, {"price": metered.id}],
    })
    sub = v1.subscriptions.retrieve(sub.id)
    dump("subscription", sub)
    item0 = sub["items"]["data"][0]
    print("subscription.items.data[0].current_period_start/end =",
          item0.get("current_period_start"), item0.get("current_period_end"))
    print("subscription.current_period_end (top-level, expect absent on Basil+) =",
          sub.get("current_period_end"))
    period_end = max(i["current_period_end"] for i in sub["items"]["data"])

    # --- meter events + dedupe ---
    ident = f"spike-1-{TENANT}"
    payload = {"event_name": METER_EVENT_NAME,
               "payload": {"stripe_customer_id": customer.id, "value": "120"},
               "identifier": ident}
    sent_at = time.time()
    ev1 = v1.billing.meter_events.create(payload)
    print("meter event 1 identifier", ev1.identifier)
    try:
        ev2 = v1.billing.meter_events.create(payload)
        print("meter event 2 (same identifier) accepted, identifier", ev2.identifier)
    except stripe.StripeError as e:
        print("meter event 2 (same identifier) rejected:", type(e).__name__, e.user_message or str(e))

    start = (int(clock.frozen_time) // 60) * 60 - 3600
    end = start + 3600 * 24
    def summary_total():
        res = v1.billing.meters.event_summaries.list(meter.id, {
            "customer": customer.id, "start_time": start, "end_time": end})
        return sum(s.aggregated_value for s in res.data)
    total, latency = poll(summary_total, lambda t: t == 120, 180)
    print(f"meter event summary total = {total} after {latency:.1f}s "
          f"(dedupe {'WORKED' if total == 120 else 'FAILED'})")
    time.sleep(5)  # let any duplicate land, re-check
    print("summary total after 5s extra =", summary_total())

    # --- advance clock, wait for draft ---
    target = period_end + 600
    v1.test_helpers.test_clocks.advance(clock.id, {"frozen_time": target})
    poll(lambda: v1.test_helpers.test_clocks.retrieve(clock.id), lambda c: c.status == "ready", 180)
    print("clock ready at", target)

    def renewal_invoices():
        return [i for i in v1.invoices.list({"customer": customer.id, "limit": 10}).data
                if i.billing_reason == "subscription_cycle"]
    invs, _ = poll(renewal_invoices, lambda l: len(l) > 0, 120)
    inv = invs[0]
    print("invoice", inv.id, "billing_reason", inv.billing_reason, "status", inv.status,
          "auto_advance", inv.auto_advance)
    inv = v1.invoices.retrieve(inv.id)
    dump("draft invoice", inv)
    for n, line in enumerate(inv.lines.data):
        dump(f"line {n}", line)

    # --- hold, adjust, finalize, pay ---
    v1.invoices.update(inv.id, {"auto_advance": False})
    item = v1.invoice_items.create({
        "customer": customer.id, "invoice": inv.id, "amount": -100, "currency": "usd",
        "description": "Spike margin-guard credit",
        "metadata": {"marginpulse_verification": inv.id},
    })
    dump("invoice item", item)
    held = v1.invoices.retrieve(inv.id)
    print("held draft status", held.status, "total", held.total, "amount_due", held.amount_due)
    dump("held draft lines", held.lines)
    fin = v1.invoices.finalize_invoice(inv.id, {"auto_advance": False})
    print("finalized status", fin.status)
    paid = v1.invoices.pay(inv.id)
    print("final status", paid.status, "amount_paid", paid.amount_paid)

    # --- last4 (Basil: invoice.charge removed; go via invoice payments) ---
    last4 = None
    payments = v1.invoice_payments.list({"invoice": inv.id,
                                         "expand": ["data.payment.payment_intent"]})
    dump("invoice payments", payments)
    for p in payments.data:
        pi = p["payment"].get("payment_intent")
        charge_id = pi.get("latest_charge") if pi else None
        if charge_id:
            ch = v1.charges.retrieve(charge_id)
            last4 = ch.payment_method_details.card.last4
    print("last4", last4)
    print("SPIKE OK")


if __name__ == "__main__":
    main()
