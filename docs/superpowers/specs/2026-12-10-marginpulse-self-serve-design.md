# MarginPulse Self-Serve: design

**Date:** 2026-12-10 · **Branch:** `feat/self-serve` (from `feat/margin-guard` @ 3fa6e6e) · **Showcase:** Sun 13 Dec 2026
**Builds on:** `2026-12-09-marginpulse-margin-guard-design.md` (rules R1–R5, data model, API) and `2026-12-09-marginpulse-ux-design.md` (screens S0–S8, tokens, copy).

## 1. Goal

Today MarginPulse runs one seeded company (Aurva Voice) on one platform Stripe key, with voice minutes hard-coded. This change turns it into a self-serve MVP:

- **Any SaaS company** can register, connect **its own Stripe (test mode)** and build a usage-based plan in **any unit**: minutes, tokens (priced per 1,000), requests, or a custom unit.
- It sends usage events with **its own per-event cost breakdown**.
- It gets the same guard Aurva has: live cost and margin, the margin floor and Deal Desk (R1–R3), verified invoices (R4) and the audit chain (R5).

It also uses Stripe more deeply: an invoice footer, the Customer Portal, meter event adjustments, billing alerts, Quotes and send-invoice (net-30) billing.

**Agreed with the user (brainstorming, 2026-12-10):**
- Build it before the showcase.
- Each company uses its own Stripe key.
- All four units are supported.
- Costs are sent with each event.
- Newly registered companies get every feature: onboarding customers, verified invoices, Deal Desk and audit.
- The approach is per-company engine with event pull.
- Stripe extras: A, B, C, D, F and G.
- Billing credits (E) go on the roadmap.

**Success criteria (Sunday):**
1. The rehearsed Aurva journey still prints `REHEARSAL OK` with no change in behaviour.
2. A **self-serve rehearsal** prints `SELF-SERVE REHEARSAL OK` against a second Stripe sandbox. It covers: register, then connect key, then token plan in Stripe, then customer via Checkout, then usage via the SDK, then margin, then usage alert, then a discount blocked with a quote, then the period advanced, then the invoice held or verified, with the verified footer on the invoice.
3. On stage, a new company is registered live and reaches a margin number in **under 3 minutes**.

**Non-goals for Sunday:** Stripe Connect / OAuth, SSO, email verification, password reset, billing credits, Stripe Tax, live mode, multi-currency (USD only), more than one unit per company.

## 2. Companies and accounts

**New table `tenants`:**

| Column | Type / content |
|---|---|
| `id` | String(100) PK. Slug from the company name plus a short random suffix; equals the existing `customer_id`/`tenant_id` strings |
| `name` | company name |
| `source` | `seeded` or `self_serve` |
| `stripe_key_enc` | Text, nullable |
| `stripe_account_id`, `stripe_account_name` | strings |
| `usage_unit` | `minutes`, `tokens`, `requests` or `custom` |
| `unit_label` | singular display label, e.g. "page"; custom only |
| `event_cursor` | last pulled Stripe event: created + id |
| `created_at` | timestamp |

- Aurva's row is created by the seed: `source=seeded`, `usage_unit=minutes`, no key.
- Rows created before this migration get a `tenants` row at upgrade time: unit minutes, source seeded.

**Registration.** `POST /api/v1/auth/register` with `{company_name, email, password}`:
- creates the tenant, its first user (`finance_admin`), a default `MarginPolicy` (shadow mode, floor 25%, at-risk band 5%, notice 14 days), and a session;
- password: at least 10 characters;
- email must be unique across all tenants;
- rate-limited like login;
- the response is the same shape as `login`.

**Teammates.** `POST /api/v1/team` (finance admin only) with `{email, role}`:
- `role` is `finance_admin` or `deal_desk`;
- returns a temporary password **once**;
- `GET /api/v1/team` lists members.

The R3 two-person rule needs a second finance admin, so this ships with the core.

## 3. Connecting Stripe and the per-company gateway

`PUT /api/v1/stripe/connection` with `{api_key}` (finance admin only):
- Accepts only `sk_test_…` or `rk_test_…`. Any `*_live_*` key is rejected with "MarginPulse only accepts test-mode keys."
- Validates the key with `Account.retrieve()`.
- Stores the key encrypted (Fernet) under a server secret `MARGINPULSE_SECRET_KEY` in `.env`. `make` refuses to start without it, and `.env.example` documents how to generate it.
- Returns `{account_id, account_name, connected_at}` and **never** the key.
- `DELETE` disconnects.

For restricted keys, Setup lists the needed permissions:
- write: Customers, Products, Prices, Subscriptions, Invoices, Invoice items, Checkout Sessions, Billing meters, meter events, meter event adjustments, billing alerts, Billing Portal, Quotes, Coupons, Subscription Schedules, Test clocks;
- read: Events, Account.

**Gateway resolution.** `get_gateway` and `get_optional_gateway` become per principal:
- a tenant with a stored key gets `LiveStripeGateway(decrypted_key)`;
- a tenant without one (seeded Aurva) gets the platform key from `settings.stripe_secret_key`, so its behaviour is unchanged;
- a self-serve tenant without a key gets 409 "Connect Stripe first" on Stripe-dependent routes.

The worker builds one gateway per tenant on each tick. Keys never appear in logs, errors, audit details or responses. The Makefile redaction filter already covers `sk_`, `rk_` and `whsec_`.

**Event intake for self-serve tenants (event pull).** Every 5 s, for each connected self-serve tenant, the worker calls `Event.list(created>cursor, types=[…], limit=100)` and processes pages oldest first through the existing `handle_event(..., tenant_id=…)`:
- **Types pulled:**
  - `invoice.created`, `invoice.paid`, `invoice.payment_succeeded`, `invoice.payment_failed`, `invoice.finalized`;
  - `checkout.session.completed`;
  - `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`;
  - `billing.alert.triggered`.
- **Duplicates:** `BillingEvent` dedupe by event id makes overlap harmless.
- **Cursor:** moves only after an event is processed. A failing event stops that tenant's page and is retried on the next tick; other tenants are unaffected.
- Seeded Aurva stays on webhooks through `stripe listen`.

If a self-serve tenant uses the **same** Stripe account as Aurva, the same event can arrive by both routes. That's safe: dedupe is by event id, and ids map to tenants through `EndCustomer.stripe_customer_id`.

## 4. Units, plans and money precision

**Unit semantics** (per tenant; one unit and one meter per company):

| Unit | Event `quantity` means | Billable quantity per event | Price entered per | Stripe meter value |
|---|---|---|---|---|
| minutes | seconds | ceil(seconds/60) (as today) | minute | billable minutes |
| tokens | tokens | tokens | 1,000 tokens | tokens |
| requests | count | count | request | count |
| custom | count | count | unit (custom label) | count |

**Precision change.** Tier prices move from `unit_amount_cents` per minute to **`unit_amount_micros` per display unit**: millionths of a dollar per minute, per 1,000 tokens, per request or per custom unit.
- The migration converts existing tiers: `unit_amount_micros = unit_amount_cents × 10,000`.
- `graduated_charge_cents(quantity, tiers, per)` computes each tier line in micros, then converts that line to cents with **Stripe's rounding rule**. `per` is 1, or 1,000 for tokens.
- The rule is confirmed by spike T0. Default assumption: round half up per line.
- Plans with whole-cent prices (Aurva) give byte-identical results, and the regression test pins this.

**Stripe price mapping:**
- Each tier sends `unit_amount_decimal` in cents per meter unit, i.e. `micros / 10,000 / per` with up to 12 decimals. Example: $0.002 per 1K tokens becomes `"0.0002"` cents per token.
- `up_to` is in meter units (tokens for tokens).
- The platform fee is a flat monthly Price in cents.

**Plan builder.** `POST /api/v1/plans` (finance admin only) with:
- `name`, `platform_fee_cents`;
- `tiers: [{up_to_display, unit_amount_micros}]`;
- `collection: {method: "charge_automatically" | "send_invoice", days_until_due}`.

In the tenant's Stripe it creates, idempotently by plan key:
- the meter on first use (`event_name = mp_usage_<tenant>`, aggregation sum, customer mapping by Stripe customer);
- a Product;
- the fee Price;
- the graduated metered Price.

Each company has 1–3 plans, with `plan_key` slugged from the name. Editing (`PUT`) creates new Prices and archives the old ones; existing subscriptions keep theirs until a Deal Desk reprice moves them. `GET /api/v1/plans` (exists) gains `unit`, `unit_label`, `per`, `collection` and micros tiers.

## 5. Usage, cost and margin

**Usage endpoint.** `POST /api/v1/usage` (API key) takes `{"events": [{event_id, customer, occurred_at, quantity, costs: {name: usd_string, …}, attributes?}]}`:
- up to 500 events per request;
- same validation as calls: known customer, not in the future, at least one cost component, decimal strings parsed to integer micros;
- the same `event_id` with the same payload returns `duplicate`; with a different payload it returns `rejected`.
- The voice endpoint `POST /api/v1/calls` is unchanged.

**Ledger** (`calls` table, reused for both endpoints). New columns:
- `unit`;
- `raw_quantity` (seconds, tokens or count);
- `costs_json` (component name to micros).

`billable_minutes` is kept as the billable-quantity column (code alias `billable_units`). The hash chain payload adds `unit`, `raw_quantity` and the sorted `costs_json`. The old voice cost columns stay filled for voice calls.

**Margin.**
- Cost per display unit = trailing-30-day `cost_total_micros` ÷ billable units × `per`.
- Revenue uses `graduated_charge_cents` with `per`.
- `MarginPolicy.default_cost_micros_per_min` and `min_basis_minutes` are read as *per display unit* and *minimum basis units* (names kept).
- The UI labels values with the tenant's unit: "/min", "/1K tokens", "/request", "/page".

**SDKs.** Python `record_usage(events)` and Node `recordUsage(events)`, with the same retries, chunking and key hygiene as `record_calls`. Setup generates cURL, Python and Node snippets for the tenant's unit, using its first customer's reference and a fresh `occurred_at`.

## 6. Onboarding the company's customers

- **Checkout link** (card plans): exists. It now uses the tenant's gateway and the chosen plan's prices, with `billing_address_collection=required` and name collection. Its metadata carries the tenant id.
- **Add customer** (send-invoice plans): `POST /api/v1/customers` with `{name, email, country, external_ref, plan_key}`. It creates the Stripe customer (name plus a billing address with country) and a `collection_method=send_invoice` subscription with `days_until_due`.
- **Import**: exists. Per tenant, it imports subscriptions on the tenant's plans.
- **(B) Customer Portal:** `POST /api/v1/customers/{id}/portal` returns `{url}` for a billing portal session in the tenant's Stripe. On first use it creates a portal configuration (invoice history, payment method update) if the account has none. The UI shows "Portal link ↗".

## 7. Invoices (R4) with the Stripe extras

The R4 flow is unchanged in shape: on `invoice.created` the invoice is held (`auto_advance=false`), verified against the ledger, then corrected or released, then finalized. Additions:

- **Per tenant.** Verification uses the tenant's gateway, plans and `per`. Quantity must match exactly. Amount must match `graduated_charge_cents` under the confirmed rounding rule (§4).
- **(A) Verified footer.** Before finalizing a verified, corrected or released invoice, MarginPulse sets:
  - the invoice `footer`: "Verified against the usage ledger by MarginPulse · ledger #<first 8 of the calls-chain head hash> · <n> events" (released invoices say "Released by <actor>: <reason>" instead);
  - an invoice `custom_fields` entry: `{"name": "Usage verified", "value": "MarginPulse"}`.
  This text is on the hosted invoice page and the PDF.
- **(G) Send-invoice plans.** After verification, `finalize` then `send_invoice`, with no `pay` call. Stripe emails a hosted invoice page with `days_until_due`. The row goes `verified → sent → paid` when `invoice.paid` arrives (or a test payment is made on the hosted page). Card plans keep `finalize → pay`.
- **(C) Cancel duplicates at the source.**
  - When the "Check Stripe" reconciliation (`/demo/stripe-sync` for seeded tenants, plus a new per-tenant `GET /api/v1/usage/reconcile`) finds Stripe ahead of the ledger, it lists the surplus meter-event identifiers MarginPulse knows about: demo injections and any identifier recorded in audit.
  - "Cancel at source" sends a **meter event adjustment** (`type=cancel`, by identifier) for each, within Stripe's 24-hour window. An audit `usage.cancelled_at_source` follows.
  - Surpluses with unknown identifiers fall back to today's invoice-time correction.
  - Spike T0 confirms how fast summaries reflect a cancellation, and whether a cancel after the draft invoice exists changes the draft. If the draft doesn't change, the button is offered **only before the period closes**.

## 8. Usage alerts (D)

`PUT /api/v1/customers/{id}/alert` with `{threshold_units}` (finance admin only; `null` deletes):
- creates a Stripe **billing alert** (`alert_type=usage_threshold`, the tenant's meter, `gte` = threshold in meter units, filtered to the customer);
- stores `stripe_alert_id` and the threshold on `end_customers`.

When `billing.alert.triggered` arrives (pulled, or by webhook for Aurva), MarginPulse writes an audit `usage.alert_triggered` and Margin Pulse shows a dismissible banner: "Acme Legal passed 5,000,000 tokens this period". Spike T0 confirms the API shape. If unavailable in the sandbox, D is cut (see §12).

## 9. Deal Desk (R1–R3) with Quotes (F)

R1–R3 are unchanged, with unit-aware labels. Reprice needs at least two plans.

**(F) Quote.** After a discount or reprice is **applied** (allowed, or approved by override), the deal row offers "Create quote":
- MarginPulse creates a Stripe **Quote** in the tenant's account for that customer: the new plan's prices, plus the coupon for discounts;
- it finalizes the quote and stores `stripe_quote_id`;
- the UI links "Quote PDF ↗" to the quote's PDF.

The quote is the customer-facing document. The change itself is still applied by MarginPulse's existing schedule or coupon flow, not by quote acceptance, which would create a new subscription. Spike T0 confirms Quotes accept the metered price; if not, the quote lists only the fee price, with a description line stating the usage tiers.

## 10. Screens (follows the UX spec's tokens, components and copy rules)

- **Register** (`/register`; the sign-in page links to it): company name, work email, password.
- **Onboarding** (`/dashboard/onboarding`; shown until complete, also reachable from Setup):
  1. Connect Stripe: test key field, a permissions hint, the connected account name.
  2. Unit and first plan: unit picker; tier editor with live examples, e.g. "40,000 tokens → $0.08"; fee; collection method.
  3. First customer: Checkout link or Add customer.
  4. Send first usage: generated snippets; the check turns green on the first event.
  5. Go live: Shadow → Enforce, with the current explanation.
- **Plans** (`/dashboard/plans`): list, create, edit (archive notice), and Stripe ids as links to the tenant's Stripe dashboard.
- **Team** (Setup section): members, add teammate, temporary password shown once.
- **Unit-aware labels everywhere:** Margin Pulse, customer detail, Deal Desk, Invoices, the Demo console (seeded tenants only), the SDK snippets.
- **Customer row actions:** Portal link (B), Set usage alert (D).
- **Invoice drawer:** shows the footer text that will be or was written (A); shows Sent / due date for net-30 (G).
- **Reconciliation:** "Cancel at source" (C) in the Demo console's Check Stripe step, and in a self-serve "Usage reconciliation" card on Setup.
- **Deal Desk history:** Create quote / Quote PDF (F).

## 11. Testing and rehearsal

- **Unit tests** with fakes for every new endpoint and every gateway call. `FakeStripeGateway` gains: accounts, meters per tenant, decimal tiers, quotes, portal, alerts, meter event adjustments, and an events list.
- **Isolation tests:** tenant A never sees tenant B's plans, customers, usage, invoices or audit. A self-serve tenant without a key gets 409 on Stripe routes.
- **Money tests:** decimal-tier charges, including whole-cent plans identical to today; token plans at tier boundaries.
- **Rehearsals (live, sandbox):**
  - `make rehearse` (Aurva, unchanged) must still pass.
  - New `make rehearse-selfserve` uses `SELF_SERVE_STRIPE_KEY` from `.env`: a **second sandbox** test key the user creates in the Stripe dashboard and types into `.env` themselves. It runs the §1 journey, with a test clock attached to the self-serve customer and an advance, and expects `SELF-SERVE REHEARSAL OK`.

## 12. Build order and cut lines

| Order | Work | Cut if late? |
|---|---|---|
| T0 | Spike in the sandbox: decimal-tier rounding; meter event adjustment timing; billing alerts API; Quotes with metered prices; Portal configuration; Events list paging | no (gates A/C/D/F details) |
| Core 1 | tenants table + migration, register, team, gateway per tenant, key encryption, connect Stripe | no |
| Core 2 | units + micros tiers (migration), plan builder → Stripe, plans API/UI | no |
| Core 3 | usage endpoint + ledger columns + chain, metering per tenant, margin per unit, SDK `record_usage` | no |
| Core 4 | event pull, customers (Checkout per tenant, Add customer net-30, import), verification per tenant incl. **G** finalize+send | no |
| Core 5 | onboarding wizard, register page, team UI, unit labels everywhere | no |
| Extra 1 | **A** footer, **B** portal | after core |
| Extra 2 | **C** cancel at source | first to cut after F, D |
| Extra 3 | **D** usage alerts | second to cut |
| Extra 4 | **F** quotes | first to cut |
| Final | self-serve rehearsal (live), Aurva rehearsal (live), final review, fixes | no |

**Cut rule:** at **Saturday 18:00 IST**, anything not reviewed and green is left out (feature-flagged off in the UI). The showcase falls back to PR #2's Aurva-only journey if the self-serve rehearsal is not green by Sunday 09:00.

## 13. Security

- Stripe keys: test mode only, encrypted at rest, never returned or logged, decrypted only to build a gateway.
- `MARGINPULSE_SECRET_KEY` lives only in `.env`. Rotating it invalidates stored keys, which must then be re-connected; this is documented.
- Registration and team endpoints: rate-limited; passwords hashed as today; the temporary password is shown once.
- Every new query is tenant-scoped. Event pull maps every Stripe object to a tenant before acting and ignores the rest.
- No new secret ever reaches the frontend, the audit log or the SDKs.
