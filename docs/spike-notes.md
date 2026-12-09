# Stripe sandbox spike notes

Script: `backend/scripts/spike_stripe_cycle.py` (run: `cd backend && ../.venv/bin/python -m scripts.spike_stripe_cycle`). Final line `SPIKE OK`. Test mode only, objects prefixed `spike_`.

## Version
- `stripe` python 14.0.1; printed `stripe.api_version = 2025-11-17.clover`. Pin `STRIPE_API_VERSION=2025-11-17.clover` (set in `.env.example`).

## Confirmed JSON paths (Basil/Clover shape)
- Subscription item period: `subscription.items.data[i].current_period_start` / `.current_period_end` (e.g. 1796836021 / 1799514421). Top-level `subscription.current_period_end` is **absent** (None). Renewal anchor = `max(item.current_period_end)`.
- Invoice line price id: `line.pricing.price_details.price` (string id; also `.product`). Legacy `line.price.id` is NOT present. Unit price: `line.pricing.unit_amount_decimal` (usage line: `"12"` = 12 cents).
- Line period: `line.period.start` / `.end`.
- Line quantity / amount: `line.quantity` (int; `quantity_decimal` string too) and `line.amount` (cents).
- Line -> subscription item: `line.parent.subscription_item_details.subscription_item` (type `subscription_item_details`). Manual invoice-item lines have `parent.type == "invoice_item_details"` with `parent.invoice_item_details.invoice_item = ii_...`, and `line.metadata` carries the invoice item's metadata.
- Invoice: `billing_reason == "subscription_cycle"`, `status`, `auto_advance`, `total`, `amount_due`. No `invoice.charge`/`payment_intent` fields.
- IMPORTANT period semantics on the renewal draft: the **metered usage line's period is the PAST period** (start 1796836020, end 1799514420) while the **licensed line's period is the NEXT period** (start 1799514421, end 1802192821). Do not use one period for all lines; the usage period is the one to match against meter summaries.
- last4: `GET /v1/invoice_payments?invoice=in_...&expand[]=data.payment.payment_intent` -> `data[].payment.payment_intent.latest_charge` -> `charges.retrieve(...).payment_method_details.card.last4` = `4242`. (`stripe.invoices.pay()` result alone has no charge.)

## Behaviour
- Meter events: `client.v1.billing.meter_events.create({event_name, payload:{stripe_customer_id, value:"120"}, identifier})`. Duplicate identifier is **rejected** with `InvalidRequestError: An event already exists with identifier ...` (not silently accepted); total stayed 120 after extra 5 s. Dedupe WORKED.
- Event summaries: `client.v1.billing.meters.event_summaries.list(meter_id, {customer, start_time, end_time})` (NOT `meters.list_event_summaries`); sum `aggregated_value`. Window must be minute-aligned. Latency from event to summary showing 120: 43 s to 66 s across runs (59 s on another). Poll with >=180 s timeout.
- Test clock advance to `period_end + 600` -> clock `ready`; renewal invoice appeared as `draft`, `billing_reason=subscription_cycle`, `auto_advance=true` at first read (Stripe auto-finalizes ~1 h later; +600 s is inside that window). Lines: platform fee 50000 (qty 1), usage 1440 (qty 120 x 12c), total 51440.
- `invoices.update(auto_advance=False)` held it: stayed `draft`.
- Negative invoice item on the held draft works: `invoice_items.create({customer, invoice: inv.id, amount: -100, currency:"usd", metadata:{marginpulse_verification: inv.id}})` -> new line (amount -100, quantity 1, `parent.type=invoice_item_details`), draft total 51340. Note: the invoice item has `discountable: false`.
- `invoices.finalize_invoice(id, {auto_advance: False})` -> `open`; `invoices.pay(id)` -> `paid`, amount_paid 51340, last4 4242.
- Webhook observation (`stripe listen` / `invoice.created`): SKIPPED, Stripe CLI not installed.

## Assumptions that failed / workarounds (affect Tasks 6, 11, 12)
1. `v1.billing.meters.list_event_summaries` does not exist in stripe-python 14; use `v1.billing.meters.event_summaries.list(meter_id, params)`.
2. This sandbox account is an **Indian entity**: creating a subscription fails with "As per Indian regulations, export transactions require a customer name and address". Customers must have `name` and `address` (country, etc.) before subscribing. Real tenant customers' end-customer records need these too.
3. Subscription creation with only `customer.invoice_settings.default_payment_method` left the first invoice unpaid (PaymentIntent never confirmed, sub went `incomplete` -> `incomplete_expired`, invoice voided, so no renewal ever occurred). Fix: set `default_payment_method` on the subscription and pass `off_session: True` (merchant-initiated). Without these, `payment_behavior=error_if_incomplete` fails with "requires additional user action" (SCA-style handling).
4. Usage-line period is the past period, licensed-line period is the next one (see above).

## Redacted excerpts
Usage line:
```json
{"amount":1440,"quantity":120,"period":{"start":1796836020,"end":1799514420},
 "pricing":{"type":"price_details","price_details":{"price":"price_1UkoAvSzEV4wiKf7ohlzNtgR","product":"prod_VmMu70zJi3jxNE"},"unit_amount_decimal":"12"},
 "parent":{"type":"subscription_item_details","subscription_item_details":{"subscription_item":"si_VmN4qjCanruC69","proration":false}}}
```
Manual credit line on held draft:
```json
{"amount":-100,"quantity":1,"metadata":{"marginpulse_verification":"in_1UkoMiSzEV4wiKf75ULG73z7"},
 "parent":{"type":"invoice_item_details","invoice_item_details":{"invoice_item":"ii_1UkoMoSzEV4wiKf73LdLQIOl"}}}
```
Run output tail:
```
meter event 2 (same identifier) rejected: InvalidRequestError An event already exists with identifier spike-1-...
meter event summary total = 120.0 after 43.2s (dedupe WORKED)
invoice in_1UkoMiSzEV4wiKf75ULG73z7 billing_reason subscription_cycle status draft auto_advance True
held draft status draft total 51340 amount_due 51340
finalized status open
final status paid amount_paid 51340
last4 4242
SPIKE OK
```
