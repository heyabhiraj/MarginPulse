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

## Period boundaries used by MarginPulse verification
- Observed (run ending 43.2 s): the subscription item period was 1796836021 -> 1799514421, while the metered usage line period on the renewal invoice was 1796836020 -> 1799514420, a 1-second offset on both ends (the meter event was sent at ...020, the subscription item period starts at ...021).
- MarginPulse verification uses the USAGE LINE's `period.start` / `period.end` as a half-open window [start, end) over meter-event timestamps. It does not use the subscription item period for usage matching.
- NOT exercised by the spike: matching usage against meter summaries by billing-period boundaries. The spike summed event summaries over a 24 h window computed from the clock's frozen_time (minute-aligned, -1 h to +23 h), not over the invoice line period.

## Behaviour (each item marked Observed or From docs)
- Meter events: `client.v1.billing.meter_events.create({event_name, payload:{stripe_customer_id, value:"120"}, identifier})`. Observed: Stripe REJECTS a duplicate identifier with `InvalidRequestError` ("An event already exists with identifier ..."); it is not silently accepted, and the summary total stayed 120 after an extra 5 s. MarginPulse treats that error as already-recorded (Ruling R-26).
- Event summaries: `client.v1.billing.meters.event_summaries.list(meter_id, {customer, start_time, end_time})` (NOT `meters.list_event_summaries`); sum `aggregated_value`. Window must be minute-aligned. Observed (only the 43.2 s run's output is recorded here): summary showed 120 after 43.2 s. Latency was measured from the start of polling, not from the send time, so it slightly understates send-to-visible latency. Other runs showed ~59 s and ~66 s but that output was not saved; treat those as unrecorded recollection. Poll with a >=180 s timeout.
- Test clock advance to `period_end + 600` -> clock `ready`; renewal invoice appeared as `draft`, `billing_reason=subscription_cycle`, `auto_advance=true` at first read (Observed). "Stripe auto-finalizes ~1 h after creation, so +600 s is inside the draft window" is From docs, not measured; the spike only observed status `draft` at the moment of first read. Lines: platform fee 50000 (qty 1), usage 1440 (qty 120 x 12c), total 51440.
- `invoices.update(auto_advance=False)` held it: stayed `draft`.
- Negative invoice item on the held draft works: `invoice_items.create({customer, invoice: inv.id, amount: -100, currency:"usd", metadata:{marginpulse_verification: inv.id}})` -> new line (amount -100, quantity 1, `parent.type=invoice_item_details`), draft total 51340. Note: the invoice item has `discountable: false`.
- `invoices.finalize_invoice(id, {auto_advance: False})` -> `open`; `invoices.pay(id)` -> `paid`, amount_paid 51340, last4 4242.
- Webhook observation (`stripe listen` / `invoice.created`): SKIPPED, Stripe CLI not installed.

## Assumptions that failed / workarounds (affect Tasks 6, 11, 12)
1. `v1.billing.meters.list_event_summaries` does not exist in stripe-python 14; use `v1.billing.meters.event_summaries.list(meter_id, params)`.
2. This sandbox account is an **Indian entity**: creating a subscription fails with "As per Indian regulations, export transactions require a customer name and address". Customers must have `name` and `address` (country, etc.) before subscribing. Real tenant customers' end-customer records need these too.
3. Subscription creation with only `customer.invoice_settings.default_payment_method` left the first invoice unpaid (PaymentIntent never confirmed, sub went `incomplete` -> `incomplete_expired`, invoice voided, so no renewal ever occurred). Fix (Observed to work): set `default_payment_method` on the subscription and pass `off_session: True` (merchant-initiated). Separately, an intermediate attempt that used `payment_behavior=error_if_incomplete` failed with "requires additional user action"; that is a failure mode hit during debugging, NOT something the final script sets.
4. Usage-line period is the past period, licensed-line period is the next one (see above).

## Not tested by the spike
- Stripe Checkout (the spike attached `pm_card_visa` directly via the API).
- Live mode, real cards, 3DS/SCA flows.
- Webhook payload shapes and delivery order; `invoice.created` was never observed (no Stripe CLI at the time).
- Demo seeding of several customers on one test clock.
- Coupons/discounts, subscription schedules.
- Multi-page invoice lines (`lines.has_more`); the spike only had 2-3 lines.
- Usage matching against meter summaries by invoice-line period (see above).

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

## Self-serve spike (T0, 2026-12-10/11)
Live sandbox run of `backend/scripts/spike_selfserve.py` (stripe-python 14.0.1, API 2025-11-17.clover, Indian entity so customers carry name + US address). Everything was tagged `metadata.spike=selfserve-t0` and cleaned up.

**Q1. Decimal graduated tiers.** Price: `billing_scheme=tiered, tiers_mode=graduated, tiers=[{up_to:1000000, unit_amount_decimal:"0.0002"},{up_to:"inf", unit_amount_decimal:"0.00015"}]` plus a flat $10 monthly price: accepted. The renewal draft has one line per tier that has usage, plus the fee line (usage lines carry the *previous* period, fee line the next). Line `description` = `"<qty> × <product> (Tier N at $0.000002 / month)"`; `pricing.unit_amount_decimal` echoes the tier price in cents. An empty tier produces no line. Rounding is **per line, half up** (to the cent), and the invoice total is the sum of rounded lines:

| Usage | Tier line(s): qty → exact → Stripe |
|---|---|
| 1,234,567 | 1,000,000 → 200.0 → 200; 234,567 → 35.18505 → 35 (total 1235 with fee) |
| 1,000,001 | 1,000,000 → 200; 1 → 0.00015 → **0** (line still present, amount 0) |
| 1,030,000 | 1,000,000 → 200; 30,000 → **4.5 → 5** (half up, not banker's) |
| 2,500 | 2,500 → **0.5 → 1** |
| 3,300 | 3,300 → 0.66 → 1 |

Consequence (spec §4, §7, plan T-verify): `graduated_charge_cents` = sum over tiers of `round_half_up(qty_in_tier × price_cents)` (use Decimal/integer micros, never float); confirmed, so the "default assumption" in §4 stands. Verification must tolerate zero-amount tier lines and compare quantity per tier line, not only the total.

**Q2. Meter event adjustments.** `meter_event_adjustments.create({"event_name":…, "type":"cancel", "cancel":{"identifier":"<event identifier>"}})` returns `status:"complete"` immediately. Summaries (`meters.event_summaries.list(meter, {customer,start_time,end_time})`) reflected events about 50 s after sending and the cancel about 40-66 s after the call (157000 → 150000 → 100000). A cancel made **before** the draft exists is in the draft (qty 150000). A cancel made **after** the draft exists (summary already updated, re-read after 30 s) does **not** change the draft's usage line (still 150000 / 30 cents). Finalizing that draft then recomputes usage: 100000 / 20 cents. No errors.
Consequence (§7 C): the draft is stale until finalization, so "Cancel at source" is useful before the period closes and also after the draft exists as long as the invoice is not finalized yet, but the draft the verifier sees then still shows the old quantity. Keep the spec's rule (offer only before period close) as the safe default; if offered while a draft is held, the verifier must re-read after finalize, not before. Allow ~90 s for summaries to settle before reconciling.

**Q3. Billing alerts.** Available. Accepted create params: `billing.alerts.create({"title":…, "alert_type":"usage_threshold", "usage_threshold":{"gte":1000, "meter":"mtr_…", "recurrence":"one_time", "filters":[{"customer":"cus_…","type":"customer"}]}})`; returned `status:"active"` (no activate call needed). Usage of 2,500 sent in two events triggered it; `billing.alert.triggered` appeared in `events.list` about 54 s after the usage was sent. Payload: `data.object.object="billing.alert_triggered"`, `data.object.customer` (cus_…), `data.object.value` (2500, the usage at trigger), `data.object.alert.id` and `.usage_threshold.{meter,gte,filters,recurrence}`, `data.object.created`. Note the event `api_version` is the account default (`2026-11-18.endive`), not the client's pinned version.
Consequence (§8 D): keep D. Map `alert.id` → `end_customers.stripe_alert_id` (or use `customer`), meter from `usage_threshold.meter`, banner value from `value`. Alerts are not instant (~1 min); banner copy must not promise real time.

**Q4. Quotes with metered prices.** `quotes.create({"customer", "line_items":[{"price":fee,"quantity":1},{"price":metered}], "discounts":[{"coupon":…}]})` accepted (draft, `amount_total` 900 = $10 fee less 10%; metered line contributes 0 up front); `quotes.finalize_quote(id)` → `open`. PDF: `client.v1.quotes.pdf(id)` returns a `StripeStreamResponse`; read bytes with `.io.read()` (valid `%PDF-`, ~22 KB). The first PDF attempt (quote for a test-clock customer, metered line) returned one transient `APIError` ("Error while communicating with one of our backends"); retries and a re-test with a metered line on a normal customer succeeded. Quotes on test-clock customers work.
Consequence (§9 F): metered prices are accepted, so no fee-only fallback is needed; retry the PDF call once on APIError.

**Q5. Customer Portal.** `billing_portal.configurations.list` was empty; `configurations.create({"business_profile":{"headline":…}, "features":{"invoice_history":{"enabled":True},"payment_method_update":{"enabled":True}}})` made one with `is_default=true`. `billing_portal.sessions.create({"customer","return_url":"http://localhost:3000/dashboard"})` returns `url` of the form `https://billing.stripe.com/p/session/<token>` and echoes `return_url`. A default portal configuration cannot be deactivated afterwards.
Consequence (§12 B): the connection step should create the default configuration if none exists (idempotent: list first); the session call is the only per-click cost.

**Q6. Events API paging.** `events.list({"created":{"gt":t}, "types":[10 spec types], "limit":100})` returns **newest first**; `has_more` + `starting_after=<last id>` pages to older events (verified with limit 3). `types` accepts **at most 20** values (21 → InvalidRequestError "You may only specify up to '20' values"). The spec's 10 types fit.
Consequence (§3 event pull): collect pages until `has_more` is false, then reverse the whole list to process oldest first; move the cursor only after each processed event. Do not rely on `ending_before`. Keep ≤ 20 types.

**Q7. Footer, custom_fields, send_invoice.** On a draft subscription invoice (`auto_advance=false`) `invoices.update({"footer":…, "custom_fields":[{"name":"Usage verified","value":"MarginPulse"}]})` is accepted, and both survive `finalize_invoice` (status `open`, `hosted_invoice_url` set). For `collection_method=send_invoice, days_until_due=30`: the first invoice is created `draft` with `auto_advance=true`, `due_date` set, `hosted_invoice_url=null`; after `update(footer)` + `finalize_invoice` the status is `open` and `hosted_invoice_url` is `https://invoice.stripe.com/i/…`; `send_invoice` then returns status `open` (stays open until paid), footer kept.
Consequence (§7 A, G): works as specified. Set `auto_advance=false` before editing, because send-invoice drafts auto-finalize otherwise; the `hosted_invoice_url` only exists after finalize, so store it from the finalize/send response.

**Q8. Restricted keys (docs knowledge, not tested).** `Account.retrieve()` (GET /v1/account) is not a normal resource permission; with a restricted key it is not reliably available, and Stripe's permission list has no distinct "Account: read" entry for it in older keys (newer dashboards show an "Account" read item under "Connect"/"Core"). Treat it as likely to fail with 403 for restricted keys. Alternative validation: a cheap authorized read such as `Customer.list(limit=1)` or `Billing.Meter.list(limit=1)` (permissions we already require), derive `account_name` from the key's `Account.retrieve` only when it succeeds, otherwise fall back to a label the user types.
Consequence (§3): validate with `Account.retrieve()` first; on permission error fall back to `Meter.list(limit=1)` instead of rejecting the key, and make "Account" read optional in the setup permission list.

**Cleanup.** Meters deactivated, prices/products archived, test clocks deleted (customers with them), coupon deleted, alert archived. Not removable: one default Billing Portal configuration (`bpc_1UlBbmSzEV4wiKf7c3bMk4SV`, cannot be deactivated while default) and the deactivated meters; test-mode only, harmless.
