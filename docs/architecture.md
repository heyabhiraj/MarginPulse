# Architecture and operational flow

Margin Guard (design spec section 7). Every call is stored in a hash-chained ledger, claimed into meter batches, and sent to Stripe by the worker. Stripe webhooks drive invoice verification; deals are checked by a pure policy function before anything reaches Stripe.

```text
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

## Modules (backend `app/`)

| Module | Responsibility | Depends on |
|---|---|---|
| `money.py` | parse USD to micros; graduated tier charge; rounding helpers | none |
| `chain.py` | append to / verify a per-tenant hash chain | models |
| `audit.py` | `record_audit(...)` (uses chain) | chain |
| `calls.py` | validate + ingest call records | money, chain, models |
| `stripe_gateway.py` | the only module that imports `stripe`; a Protocol plus real implementation | stripe SDK |
| `metering.py` | claim batches, send via gateway, backoff, dead-letter | gateway, models |
| `catalog.py` | ensure meter/products/prices; seed demo clock and customers | gateway |
| `margin.py` | cost basis, per-customer snapshot, status | money, models |
| `policy.py` | pure R1/R2 functions, no DB, no Stripe | money |
| `deals.py` | evaluate/submit/override requests; apply via gateway | policy, margin, gateway, audit |
| `verification.py` | R4 state machine | money, gateway, audit |
| `webhooks.py` | event dispatch (including legacy handling) | verification, models |
| `deps.py` | auth dependencies (`authenticate`, `require_dashboard_user`, `current_principal`) | models, security |
| `routers/*.py` | thin HTTP layers: calls, margin, deals, invoices, audit, setup, demo | services |
| `demo.py` | simulator, stripe-sync check, clock advance, duplicate injection (dev only) | calls, gateway |
| `worker.py` | loop | metering, verification, billing |

`main.py` keeps the app, middleware and legacy routes and includes the routers; the meter worker lives in `worker.py` so scaling the API never creates duplicate senders. Failure behaviour (fail closed wherever money moves) and the security posture are in spec section 10.

## Original MVP internals (CSV analytics)

```text
Next.js dashboard ── session cookie ──┐
REST clients ─────── API key ─────────┼─ FastAPI ─ shared app.analytics ─ PostgreSQL
MCP stdio server ─── API key ─────────┘                 │
                                                        └─ usage ledger + meter outbox
                                                           └─ Stripe Billing meter
```

`backend/app/analytics.py` owns CSV normalization, customer economics, leakage rules, and price simulations. REST routes and the FastMCP tools call these same functions. `backend/app/billing.py` is the shared source for API-key hashing, illustrative unit rates, idempotent usage writes, and outbox delivery.

Each billable API call validates its input and idempotency key before opening a database write. The analysis/result, one usage row, and one outbox row are committed together. A unique `(customer_id, idempotency_key)` constraint and canonical request fingerprint prevent duplicate ledger writes and reject key reuse with a changed request; failed validation occurs before the transaction and creates no usage. MCP billable tools require caller-supplied stable idempotency keys and use the same ledger/outbox writer.

The Stripe meter worker processes pending outbox rows every 30 seconds when configured. It uses a stable Stripe meter event identifier and retries failed sends; Stripe is downstream of the internal ledger. A tenant is linked to a Stripe customer during Checkout, and events without a link remain queued. Webhook signatures are verified before unique Stripe event IDs are persisted.

Dashboard passwords are scrypt-hashed and the login endpoint issues a signed eight-hour HttpOnly/SameSite=Lax cookie. A tenant can create and revoke API keys from the dashboard; secrets are shown only on creation, stored as SHA-256 digests, and revoked keys are rejected by both REST and MCP. Dashboard users can invalidate all sessions by incrementing their session version. Both authentication methods resolve to an internal tenant ID; analysis, usage, billing, and session lookups scope reads to that tenant.

An analysis may specify one three-letter ISO currency (USD by default). Mixed-currency inputs are rejected so totals are never added across currencies without conversion. This currency applies to analytics only; demonstration metering prices are USD.

Stripe subscription events update tenant subscription status and current period end. Invoice webhook summaries retain status, amount, currency, and hosted invoice/PDF links for the billing view. These records are not a full entitlement system or invoice-line reconciliation.

Development applies Alembic migrations during API startup and seeds one configured demo key and user. Production mode rejects default secrets, insecure cookies/origins, non-PostgreSQL databases, and automatic migrations. Production deployments must run Alembic separately and still provision each tenant/user securely; the demo bootstrap account is not an organization-signup system.
