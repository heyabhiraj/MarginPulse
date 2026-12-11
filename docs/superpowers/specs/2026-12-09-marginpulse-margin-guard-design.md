# MarginPulse Margin Guard — Product & Technical Design Spec

**Date:** 2026-12-09 · **Status:** Approved in brainstorming; written spec for review
**Event:** Make it Count — Stripe × The Product Folks, Bengaluru · **Track 1: Usage-Based** · Final showcase **Sun 13 Dec 2026** (live demo, no slides)
**Team capacity:** 2 people, evenings only (≈20 focused hours) · **Companion docs:** UX spec `2026-12-09-marginpulse-ux-design.md`, prototype `docs/design/prototype.html`

---

## 1. Summary

**MarginPulse is a margin guard for voice-AI vendors that bill contact centers per minute through Stripe.**
It records the cost behind every billed minute, sends billable minutes to Stripe Billing meters, and enforces two rules the software cannot break:

1. **No minute is sold below cost + floor.** Every discount or plan change is checked against the customer's real cost per minute before it can reach Stripe.
2. **No invoice is charged unverified.** Every draft usage invoice is held until Stripe's numbers match MarginPulse's call ledger to the minute and the cent.

> Pitch line: *"Your voice agents are priced per minute. Your costs aren't. MarginPulse makes sure no minute is sold below cost and no invoice goes out wrong."*

This evolves the existing MarginPulse MVP (CSV margin analytics, usage ledger, Stripe meter outbox, webhook ingestion) from *analytics that bills itself* into *margin enforcement on the customer's own usage billing*. The original CSV analysis stays as "Quick check (CSV)".

### Goals
- G1. Win on all four judging criteria (§11) with a live, end-to-end sandbox demo.
- G2. Correctness by construction: integer money, idempotent ingestion, exactly-once-effect metering, fail-closed verification, tamper-evident trail.
- G3. Easy integration: one endpoint, two tiny SDKs, shadow mode before enforcement (§4).

### Non-goals (v1)
Buyer portal and line disputes; multi-currency (USD only); sub-cent tier prices; Stripe Connect / Stripe Apps; real telephony/LLM provider integrations; SSO/SCIM; dark theme; MarginPulse billing *itself* in the demo (existing self-billing code stays but leaves the UI).

---

## 2. Customer, problem, price

**Who pays (named customer abroad):** voice-AI / voice-agent vendors that bill **US and UK contact centers per minute** — first segment: seed-to-Series-B voice-agent startups in the US/UK; second segment: Indian voice-AI exporters (their end-customer charges are cross-border; MarginPulse's own fee to an Indian vendor would be domestic, so they are not the lead segment).

**Who uses it:** finance/RevOps lead (primary), deal desk/AEs, integration engineer. Contact-center buyers benefit through verified invoices. Personas and journeys: UX spec §1–2.

**Problem.** A voice-agent minute costs STT + LLM + TTS + telephony. That cost varies 2–3× across customers (call length, model, premium voices, context size), but the price is a flat per-minute tier table in Stripe. Heavy or premium-voice customers silently become loss-making; discounts are approved in email without cost visibility; duplicate or missing usage events reach customers as disputes.

**Price (hypothesis to state as such in the pitch):** 0.5% of the usage revenue MarginPulse governs, $299/month minimum. A vendor billing $200k/month pays ≈ $1,000/month. It pays for itself if it recovers ≥ 0.5% of revenue — one blocked under-cost discount or one held duplicate-usage invoice a month. Validate with 2–3 vendor conversations before Sunday if possible.

**Demo world (all fictional):** vendor **Aurva Voice** (`aurva.example`); users `finance@aurva.example` (finance admin) and `sales@aurva.example` (deal desk); contact centers **Bluefin Health (US)**, **Lantern Retail (US)**, **Northwind Insurance (UK)** on one Stripe test clock; **Harbor Telecare (UK)** onboarded live via Checkout.

---

## 3. Use cases

| ID | Use case | Actor | Trigger → outcome | Rules | Stripe objects | In demo |
|---|---|---|---|---|---|---|
| UC1 | **Connect & observe (shadow mode)** | Engineer, Finance | Setup screen checks Stripe key, meter, plans → tenant runs in *shadow*: margins tracked, blocks/holds only recorded | R1, R4 (record-only) | Meter, Prices | Setup screen |
| UC2 | **Record calls** | Vendor platform (SDK/API) | `POST /api/v1/calls` after each call → ledger row + usage queued for Stripe; duplicates ignored | R5 | Meter events | Streamed month |
| UC3 | **Watch margin live** | Finance | Margin Pulse lists customers worst-first; below-floor alert | — | — | ✔ |
| UC4 | **Request a discount** | AE, AI agent (MCP) | Live verdict → Allowed: coupon applied; Blocked: math shown | R1 | Coupon, Subscription | ✔ allowed + blocked |
| UC5 | **Reprice a customer** | Finance, AE | New plan checked against floor → scheduled at next period with notice | R1, R2 | Subscription Schedule, tiered Price | ✔ |
| UC6 | **Approve an exception** | Finance admin (≠ requester) | Override with reason → applies to next invoice only | R3 | Coupon (`duration=once`) | optional |
| UC7 | **Verify & charge invoices** | System; Finance on exceptions | Draft invoice held → compared with ledger → finalize + pay, or stay held with diff → correction → paid | R4 | Invoice, Invoice item, Test clock | ✔ |
| UC8 | **Onboard a contact center** | AE | Checkout link → buyer pays platform fee with card → webhook links customer | — | Checkout (subscription), Customer | ✔ card 4242 |
| UC9 | **Prove it to an auditor** | Finance, auditor | Audit timeline; chain verification | R5 | — | ✔ |
| UC10 | **Quick margin check from CSV** | Anyone | Existing MVP upload → margin table | — | — | link only |

Two worked examples (numbers used everywhere — UX spec, prototype, seed data):

| Customer | Minutes / period | Cost/min (STT · LLM · TTS · Tel.) | Revenue (Standard) | Price/min | Margin | Status |
|---|---|---|---|---|---|---|
| Bluefin Health (US) | 40,120 | $0.125 (0.010 · 0.055 · 0.045 · 0.015) | $4,712.00 | $0.117 | −6.4% | Below floor |
| Lantern Retail (US) | 60,050 | $0.045 (0.007 · 0.012 · 0.015 · 0.011) | $6,604.50 | $0.110 | 59.1% | Healthy |
| Northwind Insurance (UK) | 18,010 | $0.055 (0.008 · 0.020 · 0.015 · 0.012) | $2,501.00 | $0.139 | 60.4% | Healthy |

- Lantern 30% off → $0.077/min ≥ $0.060 minimum → **Allowed**.
- Bluefin 10% off → $0.106/min < $0.167 minimum → **Blocked**.
- Bluefin → Premium → $7,119.20 → $0.177/min ≥ $0.167 → **Allowed**, margin 29.6%, effective next period.
- Cost figures are illustrative demo calibration, not market research.

---

## 4. Easy integration

### 4.1 Integration levels (adopt in minutes, enforce when trusted)
| Level | What the vendor does | What MarginPulse does |
|---|---|---|
| **L0 Quick check** | Uploads a CSV | One-off margin table (existing MVP) |
| **L1 Shadow** | Adds a Stripe restricted key + sends call records | Meters usage, tracks margin, *records* what it would block/hold |
| **L2 Enforce** | Routes discounts/plan changes through Deal Desk, API or MCP | Blocks below-floor changes; holds unverified invoices |

New tenants start in **shadow**; the demo tenant runs in **enforce**. Mode is a per-tenant setting (`margin_policies.enforcement_mode`), switchable on the Setup screen by a finance admin, audited.

### 4.2 The integration contract — one endpoint
`POST /api/v1/calls` · auth `X-API-Key` · body `{"calls": [CallRecord, …]}` (1–500 records)

```json
{
  "call_id": "call_0001",                 // unique per tenant → idempotency key
  "customer": "cc_bluefin",               // vendor's own customer reference
  "started_at": "2026-12-10T14:03:11Z",   // ISO-8601 with zone
  "duration_seconds": 412,                // integer ≥ 0
  "costs": {"stt": "0.0690", "llm": "0.3795", "tts": "0.3105", "telephony": "0.1035"},  // USD, string or number, ≤ 6 decimals, ≥ 0
  "attributes": {"model": "large", "voice": "premium"}   // optional, ≤ 2 KB, stored for drill-down
}
```
Response `200` always for a well-formed batch, with per-record results (partial success):
```json
{"results": [{"call_id": "call_0001", "status": "accepted", "billable_minutes": 7},
             {"call_id": "call_0002", "status": "duplicate", "billable_minutes": 3},
             {"call_id": "call_0003", "status": "rejected", "error": "unknown customer 'cc_x'"}]}
```
- **Idempotent by `call_id`:** resending the same record returns `duplicate`; resending a *different* payload with the same `call_id` returns `rejected` with `"call_id already recorded with different data"`.
- **Billable minutes:** `0` if `duration_seconds < 10` (failed connects are free to the buyer; their cost still counts toward cost basis); otherwise `ceil(duration_seconds / 60)`.
- **Batch errors** (not per-record): `413` for > 500 records, `422` for malformed JSON shape, `401` bad key.

### 4.3 Other surfaces
- **SDKs (tiny, zero/stdlib dependencies):** Python `sdk/python/marginpulse.py` → `MarginPulse(api_key, base_url).record_calls(calls)`; Node `sdk/node/marginpulse.mjs` → `new MarginPulse({apiKey, baseUrl}).recordCalls(calls)`. Both split into 500-record batches and retry 429/5xx with exponential backoff (0.5s, 1s, 2s; 3 retries) — safe because ingestion is idempotent.
- **MCP tools for AI agents** (existing server extended): `get_margin`, `propose_discount`, `propose_reprice`. Agents can **propose**; the policy engine decides; agents can never approve overrides.
- **OpenAPI** at `/docs` (FastAPI, existing).
- **CSV import** (existing).
- **Stripe connection:** v1 reads `STRIPE_SECRET_KEY` from env (a restricted key in production) — required permissions: Customers R, Subscriptions W, Subscription Schedules W, Coupons W, Invoices W, Invoice Items W, Prices R, Products R, Billing Meters W (events), Checkout Sessions W, Test Clocks W (test mode only). Webhook events to enable: `invoice.created`, `invoice.finalized`, `invoice.paid`, `invoice.payment_failed`, `checkout.session.completed`, `customer.subscription.updated`, `customer.subscription.deleted`, `subscription_schedule.updated`.
- **Adopting existing subscriptions:** `POST /api/v1/setup/sync-stripe` imports Stripe customers whose subscription contains a managed metered price as end customers.
- **Time to first call** is measured (tenant created → first accepted call) and shown on Setup.

---

## 5. Rules the software cannot break

Definitions (all integers): cents for prices/revenue, **micros** (1 USD = 1,000,000) for costs; floor in **basis points** (2500 = 25%).

**R1 — Margin floor.** For end customer *e* and a proposed change:
- Cost basis `C` (micros/min) = Σ cost ÷ Σ billable minutes of *e*'s calls with `started_at` in the trailing 30 days, if those minutes ≥ `min_basis_minutes` (500); else the tenant's `default_cost_micros_per_min` (60,000). Source recorded as `trailing_30d` or `default`.
- Volume `V` = trailing-30-day billable minutes, minimum 1.
- Revenue after change `R` (cents) = `platform_fee_cents + graduated_charge_cents(V, tiers)`, then × (1 − percent_off/100), rounded down to a cent.
- Effective price `P_eff` (micros/min) = `R × 10,000 ÷ V` (floor division).
- Minimum price `P_min` (micros/min) = `ceil(C × 10,000 ÷ (10,000 − floor_bps))`.
- **Allowed iff `P_eff ≥ P_min`.** Equality is allowed. Enforce mode: blocked changes never reach Stripe. Shadow mode: change proceeds, decision stored as `would_block`.
- Discounts are percent-off only, integer 1–100, duration `once` or `forever`.

**R2 — No surprise repricing.** A plan change takes effect at the first billing-period boundary ≥ `now + notice_days` (14), where `now` is the customer's Stripe clock time (test clock `frozen_time` if attached, else real time). Implemented as a Subscription Schedule (current phase → new phase). Discounts are buyer-favourable and apply from the next invoice. Notice due date = effective date − 14 days; recorded and audited (sending the email itself is out of scope for v1).

**R3 — Two-person override.** A blocked request can be approved only by a `finance_admin` who is not the requester, with a reason of ≥ 10 characters. Overridden discounts are created with `duration=once` (next invoice only). Plan changes cannot be overridden in v1 (choose a different plan).

**R4 — Never charge an unverified amount.** For every draft invoice with `billing_reason = subscription_cycle` of a managed customer:
1. **Hold first** (enforce): set `auto_advance=false` before anything else. If the hold call fails, the webhook returns `500` so Stripe retries and keeps the invoice in draft.
2. **Wait for usage:** if any of the customer's meter batches with `meter_timestamp` in the usage line's period are not yet `sent`, status `waiting`; recheck every 30 s; after 50 min still waiting → `held` ("usage still not delivered").
3. **Compare:** `ledger_qty` = Σ `value` of sent batches in the period; `expected_cents = graduated_charge_cents(ledger_qty, plan tiers)`; from Stripe: usage line `quantity`, `amount`, plus Σ amounts of correction items MarginPulse added to this invoice.
4. **Verified iff** (`stripe_qty == ledger_qty` and `stripe_amount == expected_cents`) or (a correction exists and `stripe_amount + corrections == expected_cents`).
5. Verified → finalize (`auto_advance=false`) then pay → `verified` → `paid`/`payment_failed` via webhooks. Mismatch → `held` with diff. Shadow mode: never touches the invoice; records `shadow_match`/`shadow_mismatch`.
6. Finance-admin actions on a held invoice: **Apply correction** (adds one invoice item of `expected − stripe` cents with description `Correction: {n} unverified minutes removed (MarginPulse)` or `Correction: {n} unbilled minutes added (MarginPulse)`, then re-verifies) · **Release without changes** (reason required; finalize + pay; `released`) · **Recheck**.
7. Invoices with other billing reasons (e.g., the first Checkout invoice) are recorded as `not_checked`.

**R5 — Tamper-evident trail.** Call ledger rows and audit events are hash-chained per tenant: `row_hash = sha256(prev_hash + "|" + canonical_json(fields))`, genesis `prev_hash = "0"*64`. `GET /api/v1/audit/verify` recomputes both chains and returns the first broken record, if any.

---

## 6. Stripe design

| Object | Configuration (idempotent, by `lookup_key` / metadata) |
|---|---|
| Meter | `display_name "Voice minutes"`, `event_name voice_minutes`, `default_aggregation.formula sum`, customer mapping payload key `stripe_customer_id`, value key `value` |
| Product | "Voice agent minutes" (metered) and "Platform fee" |
| Price `mp_platform_fee_v1` | $500.00 / month, licensed |
| Price `mp_minutes_standard_v1` | metered on the meter, `billing_scheme tiered`, `tiers_mode graduated`: up to 10,000 @ 12¢; up to 50,000 @ 10¢; inf @ 9¢ |
| Price `mp_minutes_premium_v1` | same shape: 18¢ / 16¢ / 14¢ |
| Test clock | one per demo reset; 3 customers (Stripe's per-clock limit) with `pm_card_visa` as default payment method |
| Subscriptions | items: platform fee ×1 + one metered price |
| Checkout Session | `mode=subscription`, line items platform fee + metered price, metadata `{tenant_id, external_ref, name, country}` (live onboarding; Checkout cannot attach a test clock) |
| Coupons | percent-off, `duration once|forever`, idempotency key = deal request id |
| Subscription Schedules | created from subscription; phase 2 swaps the metered price at the effective date |
| Invoices / Invoice items | held, compared, corrected, finalized, paid |
| Webhooks | events listed in §4.3; local dev via `stripe listen --forward-to localhost:8000/api/v1/billing/webhook` |

- Tier prices are whole cents so ledger and Stripe agree exactly; sub-cent pricing needs Stripe's rounding rules (post-hackathon).
- **API version pinned** in config (`STRIPE_API_VERSION`), value taken from the spike (Task 1) = the SDK's default. Code reads periods from **subscription items** and line prices from `pricing.price_details.price` (Basil field locations), confirmed in the spike.
- **Meter batching:** one meter event per *batch* (per customer, per worker tick) rather than per call. Batch identifiers are fixed at claim time, so a retried send reuses the identifier and Stripe deduplicates — exactly-once effect even if the worker dies mid-send.

---

## 7. Architecture

```
Voice platform / simulator ──POST /api/v1/calls──► FastAPI ─► calls (ledger, chained) ─┐
AI agent (MCP stdio) ─────────────────────────────►   │                                │ claim
Dashboard (Next.js, session cookie) ──────────────►   │                                ▼
                                                      │                         meter_batches
                                                      │                                │ send (worker)
                                                      ├─ policy (pure) ◄─ deals ──► Stripe: Coupon / Schedule
                                                      ├─ margin (read models)          ▼
Stripe ──webhooks──► /api/v1/billing/webhook ─► dispatcher ─► verification ─► Stripe: hold / item / finalize / pay
Worker process (python -m app.worker): claim+send meter batches · recheck waiting verifications · legacy outbox
```

Module boundaries (backend `app/`):
| Module | Responsibility | Depends on |
|---|---|---|
| `money.py` | parse USD → micros; graduated tier charge; rounding helpers | — |
| `chain.py` | append to / verify a per-tenant hash chain | models |
| `audit.py` | `record_audit(...)` (uses chain) | chain |
| `calls.py` | validate + ingest call records | money, chain, models |
| `stripe_gateway.py` | the **only** module that imports `stripe`; a Protocol + real implementation | stripe SDK |
| `metering.py` | claim batches, send via gateway, backoff, dead-letter | gateway, models |
| `catalog.py` | ensure meter/products/prices; seed demo clock + customers | gateway |
| `margin.py` | cost basis, per-customer snapshot, status | money, models |
| `policy.py` | **pure** R1/R2 functions, no DB, no Stripe | money |
| `deals.py` | evaluate/submit/override requests; apply via gateway | policy, margin, gateway, audit |
| `verification.py` | R4 state machine | money, gateway, audit |
| `webhooks.py` | event dispatch (incl. legacy handling moved from `main.py`) | verification, models |
| `deps.py` | auth dependencies moved from `main.py` (`authenticate`, `require_dashboard_user`, `current_principal`) | models, security |
| `routers/*.py` | thin HTTP layers: calls, margin, deals, invoices, audit, setup, demo | services |
| `demo.py` | simulator, stripe-sync check, clock advance, duplicate injection (dev only) | calls, gateway |
| `worker.py` | loop | metering, verification, billing |

`main.py` keeps the app, middleware, legacy routes, and gains `include_router` calls; its meter worker moves to `worker.py` (prevents duplicate senders when the API scales).

---

## 8. Data model (migration `0006_margin_guard`)

Existing `customer_id` columns mean *tenant*; new tables call it `tenant_id`.

| Table | Columns (key ones) | Constraints |
|---|---|---|
| `end_customers` | `id` str(36) pk, `tenant_id`, `external_ref`, `name`, `country` (ISO-2), `plan_key`, `stripe_customer_id`, `stripe_subscription_id`, `stripe_clock_id` null, `period_start`, `period_end`, `created_at` | unique(`tenant_id`,`external_ref`); unique(`stripe_customer_id`) |
| `calls` | `id` pk, `tenant_id`, `end_customer_id` fk, `call_id`, `started_at`, `duration_seconds`, `billable_minutes`, `cost_stt_micros`, `cost_llm_micros`, `cost_tts_micros`, `cost_telephony_micros`, `cost_total_micros` (BigInteger), `attributes_json`, `payload_hash`, `meter_batch_id` fk null, `prev_hash`, `row_hash`, `created_at` | unique(`tenant_id`,`call_id`); index(`end_customer_id`,`started_at`) |
| `meter_batches` | `id` str(36) pk, `tenant_id`, `end_customer_id`, `stripe_customer_id`, `value`, `identifier` (unique, `mpb_{id}`), `meter_timestamp` int, `status` (`pending`/`sent`/`dead`), `attempts`, `next_attempt_at`, `last_error`, `sent_at` | index(`status`,`next_attempt_at`) |
| `pricing_plans` | `tenant_id`, `plan_key` (`standard`/`premium`), `name`, `tiers_json` `[{"up_to":10000,"unit_amount_cents":12},…,{"up_to":null,…}]`, `platform_fee_cents`, `stripe_metered_price_id`, `stripe_platform_price_id` | pk(`tenant_id`,`plan_key`) |
| `margin_policies` | `tenant_id` pk, `floor_bps` 2500, `at_risk_band_bps` 500, `notice_days` 14, `default_cost_micros_per_min` 60000, `min_basis_minutes` 500, `enforcement_mode` (`shadow`/`enforce`), `stripe_meter_id`, `first_call_at`, `created_at` | — |
| `deal_requests` | `id` str(36) pk, `tenant_id`, `end_customer_id`, `kind` (`discount`/`reprice`), `params_json`, `requested_by`, `requester_kind` (`user`/`api`/`agent`), `status` (`allowed`/`blocked`/`would_block`/`override_pending`/`overridden`/`applied`/`failed`), `decision_json`, `approver`, `override_reason`, `stripe_object_id`, `effective_at`, `notice_due_at`, `created_at` | index(`tenant_id`,`created_at`) |
| `invoice_verifications` | `stripe_invoice_id` pk, `tenant_id`, `end_customer_id`, `period_start`, `period_end`, `status`, `stripe_quantity`, `ledger_quantity`, `stripe_amount_cents`, `expected_amount_cents`, `correction_cents`, `invoice_total_cents`, `ledger_cost_micros`, `realized_margin_bps`, `card_last4`, `diff_json`, `first_seen_at`, `updated_at` | — |
| `audit_events` | `id` pk, `tenant_id`, `actor`, `actor_kind`, `action`, `subject_type`, `subject_id`, `details_json`, `request_id`, `prev_hash`, `row_hash`, `created_at` | index(`tenant_id`,`created_at`) |
| `chain_heads` | `tenant_id`, `chain` (`calls`/`audit`), `last_hash`, `length` | pk(`tenant_id`,`chain`) |
| `dashboard_users` (alter) | add `role` (`finance_admin`/`deal_desk`, default `finance_admin`); drop unique on `customer_id` | — |

The legacy self-billing tables (`usage_events.unit_price` is a float) are left untouched; they are outside the demo path. Converting them to integer cents is on the roadmap.

Invoice verification statuses: `verifying`, `waiting`, `verified`, `held`, `released`, `paid`, `payment_failed`, `not_checked`, `shadow_match`, `shadow_mismatch` (UI labels: UX spec §5 S4).

---

## 9. API (new; all under `/api/v1`, existing error envelope and `X-Request-ID`)

| Method & path | Auth | Purpose |
|---|---|---|
| `POST /calls` | key/session | Ingest 1–500 call records (§4.2) |
| `GET /margin/customers` | key/session | Per-customer snapshot for the current period + trailing-30d basis; totals |
| `GET /margin/customers/{id}` | key/session | Detail: math, cost mix, recent 50 calls, deal history |
| `POST /deals/evaluate` | key/session | Dry-run verdict (no record, no Stripe) |
| `POST /deals` | key/session | Submit `{end_customer_id, kind, percent_off?, duration?, plan_key?}` → decision, applied if allowed |
| `GET /deals` | key/session | History + pending approvals |
| `POST /deals/{id}/override-request` | session | Mark blocked request `override_pending` |
| `POST /deals/{id}/approve` | session, finance_admin ≠ requester | R3 |
| `GET /invoices` | key/session | Verifications list |
| `POST /invoices/{id}/recheck` | session | Re-run R4 |
| `POST /invoices/{id}/correct` | session, finance_admin | Add correction + re-verify |
| `POST /invoices/{id}/release` | session, finance_admin, `{reason}` | Finalize + pay held invoice |
| `GET /audit?kind=&limit=` | session | Timeline |
| `GET /audit/verify` | session | Chain check |
| `GET /setup/status` | session | Checks: Stripe key/mode, meter, plans, first call, last webhook, mode |
| `PUT /setup/mode` | session, finance_admin | `shadow`/`enforce` |
| `POST /setup/checkout-link` | session | Checkout URL for a new contact center |
| `POST /setup/sync-stripe` | session, finance_admin | Import managed subscriptions |
| `POST /demo/simulate` · `GET /demo/progress` · `GET /demo/stripe-sync` · `POST /demo/inject-duplicate` · `POST /demo/advance-clock` | session; **only when `APP_ENV=development` and `DEMO_CONSOLE=true`** | Demo console |

Principals: dashboard user (role from `dashboard_users.role`); API key → role `integration` (may ingest, read, evaluate, submit; never approve/correct/release/change mode); MCP → API key with `requester_kind=agent`.

---

## 10. Error handling, security and enterprise posture

**Fail closed everywhere money moves:** missing cost data → default cost + note (never "unknown = allowed"); Stripe error while applying an allowed deal → request `failed`, audited, nothing half-applied (coupon creation is idempotent by request id; retry is safe); verification uncertainty → hold.

**Ingestion:** per-record validation; `Decimal` parsing, reject > 6 decimals, negatives, NaN/Infinity, values > $10,000 per component; unknown customer → rejected; future `started_at` more than 5 minutes ahead → rejected.

**Metering:** batches claimed in one transaction (`SELECT … FOR UPDATE SKIP LOCKED` on PostgreSQL); send with fixed identifier; backoff `min(2^attempts, 300)` s; `dead` after 8 attempts → audit `meter.batch_dead` + Setup check turns red; dead batches in an invoice period make R4 hold the invoice.

**Webhooks:** signature verified; event id dedupe (existing); handlers re-fetch the object from Stripe (ordering-safe); unknown customer → `200` + ignored with log (Stripe must not retry forever); handler exception → `500` (Stripe retries; R4's hold-first means retries are safe).

**Late calls:** a call ingested after its period's invoice exists is claimed into a batch with the current timestamp and bills in the next period; the ledger shows the period it was billed in.

**Security (implemented):** tenant scoping on every query; hashed API keys (existing); scrypt passwords and signed HttpOnly cookies (existing); role checks server-side; demo endpoints disabled outside development; rate limit configurable (`RATE_LIMIT_PER_MINUTE`, default 600 to accommodate 3-second dashboard polling); no call transcripts or PII stored — only metadata and costs.

**Enterprise roadmap (write-up only):** SSO (OIDC/SAML) + SCIM; PostgreSQL row-level security per tenant; per-tenant Stripe restricted keys in a KMS; Stripe Connect / OAuth for vendors outside India; streaming ingestion (Kafka/Redpanda) and a columnar store for >10k calls/s; Merkle-batched ledger anchoring; Metronome for enterprise commits/contracts; SOC 2 controls; OpenTelemetry tracing; buyer portal with line disputes → credit notes.

---

## 11. Judging-criteria map

| Criterion | How Margin Guard scores |
|---|---|
| Originality | Margin enforcement (not analytics, not credit wallets) for a named niche: voice-AI vendors × contact centers. Trust mechanism on both sides: vendor (R1) and buyer (R4). |
| Depth of Stripe usage | Meters + graduated tiered metered prices + flat price + Subscriptions + Subscription Schedules + Coupons + Test clocks + Invoices (hold/correct/finalize/pay) + Invoice items + Checkout + Webhooks. |
| Working demo | Test card charged end to end twice: Checkout (platform fee) and verified renewal invoices; webhooks visibly flip statuses (Held → Verified → Paid). |
| Real-world use | Named buyer, concrete price (0.5% of governed revenue, $299 min), worked unit economics (§3). |

---

## 12. Testing strategy

- **Unit (pure):** `money` (tier math vs hand-computed values from §3; parsing edge cases), `policy` (boundary `P_eff == P_min` allowed; 1 micro below blocked; default-cost path; R2 date math incl. month-end clamping and notice crossing), `chain` (tamper detection).
- **Service tests with in-memory SQLite + `FakeStripeGateway`:** ingestion idempotency & partial success; metering claim/send/retry/dead-letter and identifier reuse; deals in enforce vs shadow; override two-person rule; verification match/mismatch/waiting/correction/release/shadow; webhook dispatch incl. Basil-shaped payload fixtures; Checkout onboarding race (webhook before row exists).
- **Frontend (Vitest + Testing Library):** status pill labels/icons, MarginBar aria-label, Deal Desk verdict rendering and role gating, invoice drawer actions, empty/error states.
- **SDKs:** Python with a local HTTP stub; Node with `node --test`.
- **Rehearsal (E2E against the sandbox):** `make rehearse` resets the demo clock, streams a month, waits for Stripe sync, injects 20 duplicates, advances the clock, asserts Bluefin `held` → correction → `paid`, others `paid`. Run before every rehearsal and on the morning of the showcase.
- Existing 30 backend tests and frontend tests stay green (dashboard tests move with the CSV page).

---

## 13. Scope, schedule, risks

**Must:** ingestion + simulator, Stripe bootstrap/seed, meter batching worker, margin read models, policy + deals (R1–R3), verification (R4), webhooks, Checkout onboarding, setup status, audit + chain (R5), dashboard screens (Pulse, Customer, Deal Desk, Invoices, Audit, Setup, Demo console), rehearsal script, one-page write-up.
**Should:** SDKs, MCP tools, sync-stripe import, presenting mode.
**Won't (v1):** items in §1 Non-goals and §10 roadmap.

**Schedule (evenings):** Wed 9 — spike (Task 1) + foundations · Thu 10 — ingestion, metering, catalog · Fri 11 — margin, policy, deals, webhooks, verification · Sat 12 — frontend, rehearsal, write-up · Sun 13 — on-site build session is buffer only.

**Risks & mitigations:**
| Risk | Mitigation |
|---|---|
| Test-clock behaviour for meter events / draft timing differs from assumptions | Task 1 spike proves the full cycle first; advance clock to **period end + 10 min** (inside the ~1 h draft window) |
| Basil field locations (periods, line prices) | Spike prints real payloads; fixtures copied from them |
| Venue Wi-Fi breaks webhooks | Phone hotspot; `stripe listen` running before demo; optional 2–3 min demo video submitted as backup |
| Stripe test-mode rate limits | Batched meter events (3 per tick), not per call |
| Time (≈20 h) | Strict Must list; tasks ordered so a demo exists after Fri even if the frontend is partial |

**Assumptions to confirm:** team accepts the buyer framing in §2; Stripe sandbox is available to the team account; Docker is available on the demo laptop.
