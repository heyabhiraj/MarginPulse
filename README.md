# MarginPulse Margin Guard

**Your voice agents are priced per minute. Your costs aren't. MarginPulse makes sure no minute is sold below cost and no invoice goes out wrong.**

Margin Guard sits on a voice-AI vendor's Stripe usage billing. It records the cost behind every billed minute, sends billable minutes to Stripe Billing meters, blocks discounts that would sell below cost plus a margin floor (R1), and holds every renewal invoice until Stripe's numbers match the call ledger to the minute and the cent (R4). Design: `docs/superpowers/specs/2026-12-09-marginpulse-margin-guard-design.md`; one-pager: `docs/one-pager.md`; architecture: `docs/architecture.md`.

## Margin Guard quickstart

Prerequisites: Python 3.12 virtualenv at `.venv` with `backend/requirements.txt` installed, Node ≥ 22 to run the frontend; Node ≥ 24.15 to run its tests (jsdom) — e.g. Homebrew's node, the Stripe CLI (`brew install stripe/stripe-cli/stripe`), and a Stripe **sandbox** key (`sk_test_...`) in `.env` (`cp .env.example .env`, then set `STRIPE_SECRET_KEY`). Docker is not required.

```sh
make demo-reset     # fresh SQLite DB, migrations, Stripe catalog + demo world (enforce mode)
make dev            # stripe listen + API (demo console on) + worker, in the background
cd frontend && npm install && npm run dev     # in another terminal
```

1. Open <http://localhost:3000/dashboard> and sign in as the demo finance user (`DEMO_EMAIL` / `DEMO_PASSWORD` from `.env`; default `finance@aurva.example`).
2. Run the **Demo console** (simulate a month, inject duplicate minutes, advance the clock), or run the scripted rehearsal in a terminal: `make rehearse` (expects `REHEARSAL OK`).
3. `make stop` shuts down the background processes (logs are in `.superpowers/run/`).

The webhook signing secret is never written to disk: `make dev` fetches it from the Stripe CLI and hands it only to the API and worker processes; the Stripe CLI gets the key through `STRIPE_API_KEY` (not the command line), every background log is piped through a redaction filter, and `make dev` returns only once the API is healthy and `stripe listen` is ready (otherwise it stops everything and exits 1).

Other targets: `make stripe-bootstrap` (catalog only), `make webhooks` (foreground `stripe listen`, for Docker), `make test` (backend, frontend, SDK suites; frontend tests use a Node ≥ 24.15, preferring `/opt/homebrew/bin/node`, and are skipped with a message otherwise), `make up` and `make docker-demo-reset` (Docker Compose alternative; set `STRIPE_WEBHOOK_SECRET` and `DEMO_CONSOLE=true` in `.env` for it).

### Self-serve secret key

`make dev` (and production) needs `MARGINPULSE_SECRET_KEY` in `.env`: the Fernet key that encrypts the Stripe keys self-serve companies connect. It lives only in `.env`; never commit it.
Generate one with `.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and paste it after `MARGINPULSE_SECRET_KEY=`.
Rotating it makes every stored Stripe key unreadable: each self-serve company must reconnect Stripe afterwards (seeded Aurva uses `STRIPE_SECRET_KEY` and is unaffected).

### Self-serve

Any SaaS company can also run MarginPulse on its own Stripe sandbox, next to the seeded Aurva demo:

1. **Register** at `/register` with a company name, email and password. The company starts in shadow mode (floor 25 %, notice 14 days) as its first finance admin; add a second finance admin on the Setup page (Team) for two-person approvals.
2. **Connect a Stripe test key** in onboarding (`/dashboard/onboarding`; `sk_test_…`, or a restricted `rk_test_…`). Live keys are refused. The key is stored encrypted under `MARGINPULSE_SECRET_KEY` and never shown, logged or audited again. A restricted key needs write access to Customers, Products, Prices, Subscriptions, Invoices, Invoice items, Checkout Sessions, Billing meters, meter events, meter event adjustments, billing alerts, Billing Portal, Quotes, Coupons, Subscription Schedules and Test clocks, plus read access to Events (Account read is optional: without it, type an account label). Seeded Aurva always uses `STRIPE_SECRET_KEY` and cannot connect its own key.
3. **Pick a unit and build a plan** (onboarding, then `/dashboard/plans`): minutes (priced per minute), tokens (per 1,000 tokens), requests (per request) or a custom unit (per unit, with your own label). One unit and one Stripe meter per company; 1–3 plans, card or send-invoice (net-N).
4. **Add customers** by Checkout link (card plans) or Add customer (send-invoice plans), then send usage with its costs to `POST /api/v1/usage` (see [`sdk/README.md`](sdk/README.md)).

Self-serve companies receive their Stripe events by a pull in the worker (every `EVENT_PULL_SECONDS`, default 5) instead of webhooks. The self-serve rehearsal (`make rehearse-selfserve`, expects `SELF-SERVE REHEARSAL OK`) uses `SELF_SERVE_STRIPE_KEY` from `.env` if set, else `STRIPE_SECRET_KEY`: with one key both companies live on one Stripe account, the self-serve company getting its own meter, products, prices and customers, and the platform webhook answering its events as foreign (its own event pull processes them). For a clean split, type the test key of a second sandbox into `SELF_SERVE_STRIPE_KEY` yourself.

### Showcase checklist

1. Keep the machine awake (`caffeinate -dims`) and make sure nothing else runs `make dev` or `make demo-reset` against this checkout.
2. Dry run: `make stop && make demo-reset && make dev`, then `make rehearse` (expects `REHEARSAL OK`).
3. Clean stage state (the rehearsal advances the test clock): `make stop && make demo-reset && make dev`, then `make rehearse-selfserve` (expects `SELF-SERVE REHEARSAL OK`) to prepare the self-serve company "Acme AI" for step 7, then start the frontend. Aurva stays unadvanced; only Acme AI's test clock is advanced. Acme AI's login is `SELF_SERVE_DEMO_EMAIL` from `.env` (default `finance@acme-ai.example`) with the `DEMO_PASSWORD` password; the script prints the email (with a `+suffix` if an earlier run on this database took it).
4. Once before the show, click through the whole UI path on a fresh reset with two browser profiles (the `DEMO_EMAIL` finance admin and the `DEMO_SALES_EMAIL` deal-desk user, for the two-person approval), then reset again with step 3.
5. On stage, show Margin Pulse, a customer and the Deal Desk *before* advancing the clock: the advance rolls every customer into a new billing period, so usage starts again from zero. Don't switch Shadow/Enforce mid-demo (in Shadow mode held invoices can't be corrected or released).
6. If an invoice stays "Verifying" after the clock advance, a webhook was missed (`stripe listen` does not retry a failed delivery, e.g. after a Wi-Fi drop): find the `invoice.created` event id in `.superpowers/run/stripe-listen.log` and run `stripe events resend <evt_id>`, or reset with step 3 and run the demo again.
7. Self-serve segment (after Aurva):
   1. Register a new company live at `/register` (not the prepared one). In onboarding enter the Stripe test key, pick tokens and build a **no-fee** token plan (platform fee $0; e.g. first 1,000,000 tokens at $0.002/1K, then $0.0015/1K; send invoice, net 30). A no-fee plan keeps the snippet's ~30 % margin, so the Deal Desk numbers below hold.
   2. **Add customer** (net-30) on that plan. Only once the customer exists, run the usage snippet from onboarding for it. Switch the company to **Enforce** on Setup.
   3. Margin Pulse shows price and cost per 1K tokens; with a usage alert set on the customer below the usage sent (set it before the usage crosses it), the alert banner appears about a minute later.
   4. Deal Desk: a 10 % discount is blocked by the 25 % floor; a 2 % discount is applied. Create its quote and open the PDF.
   5. For the verified-invoice footer, Sent / due date and the customer portal, sign in as the company prepared by `make rehearse-selfserve` in step 3 (run after the final `make demo-reset`): its clock is already advanced and its net-30 invoice is verified and sent. Don't advance the clock for the live company.
   6. Don't edit a plan that already has customers; build a new plan instead.

### Integration

- Send one record per finished call to `POST /api/v1/calls`; copy-paste Python and Node SDK snippets (zero dependencies) and cURL are in [`sdk/README.md`](sdk/README.md). Run in shadow mode first (decisions are recorded as `would_block`, nothing is blocked), then switch to enforce.
- AI agents use the MCP server (`mcp-server/server.py`): `get_margin`, `propose_discount`, `propose_reprice`. Agents can propose but never approve; approval needs a second finance admin (R3).

---

## Original MarginPulse MVP (CSV analytics)

MarginPulse is a demonstrable, usage-based profitability analytics MVP for international SaaS and API businesses. It provides a shared Python analytics service through a FastAPI REST API and FastMCP tools, with a Next.js dashboard, PostgreSQL persistence, an internal usage ledger, and an optional Stripe Billing integration.

The sample dashboard data and rates are illustrative only. No Stripe charge, customer trend, or statistical significance is fabricated. A locally configured demo API key is used for development; configure real tenant keys and dashboard authentication before production deployment.

### What works in the MVP

- Upload customer CSV data and calculate revenue, variable cost, contribution margin and percentage, per-usage unit economics, and a deterministic profitability classification.
- Reject invalid and negative numeric records, skip exact duplicate rows, aggregate valid rows with the same customer ID, and safely represent ratios when revenue or usage is zero.
- Find negative margins, customer cost-to-revenue ratios above 80%, high-usage accounts with margins below 20%, and rank the observed cost categories.
- Simulate a price increase from 0% to 500%, assuming constant usage and costs (no churn or demand elasticity model).
- Persist analysis data with tenant scoping, hashed API keys, request IDs, shared database-backed per-minute rate limits, idempotency keys, an internal usage ledger, and a transactional Stripe meter outbox.
- Serve REST API documentation at `/docs`, expose four shared analytics operations through MCP, and show sample insights and uploaded analysis in the dashboard.
- Create, list, and revoke tenant API keys from the authenticated dashboard; generated secrets are returned only once. Dashboard users can also revoke all active sessions.
- Track subscription and payment state from Stripe webhooks, and expose invoice summaries and links in billing history.
- Create Stripe Checkout sessions and verify/idempotently record Stripe webhooks when Stripe test credentials and a recurring Stripe price are configured. Meter delivery is retried from the outbox.

### Quick start (Docker Compose)

Requirements: Docker with the Compose plugin.

```sh
cp .env.example .env
docker compose up --build
```

Open:

- Home: <http://localhost:3000>
- Dashboard: <http://localhost:3000/dashboard>
- API docs: <http://localhost:3000/docs> (or <http://localhost:8000/docs>)
- Health check: <http://localhost:8000/health>

The default development API key is `mp_demo_key_change_me`; the dashboard demo login is `owner@example.com` / `mp_demo_password_change_me`. Replace these, `SESSION_SECRET`, and `POSTGRES_PASSWORD` before exposing the service. API keys are hashed into the database; dashboard passwords use scrypt, and successful login issues an eight-hour signed HttpOnly, SameSite=Lax cookie. The configured demo user and key belong to `DEMO_CUSTOMER_ID`; configure one key/user per tenant using a secure provisioning mechanism before production use.

To run MCP over stdio in a separate terminal:

```sh
MCP_API_KEY=mp_demo_key_change_me docker compose --profile mcp run --rm mcp
```

Or set `MCP_API_KEY` to a generated active key in `.env`, then run:

```sh
docker compose --profile mcp run --rm mcp
```

MCP uses the same database/API key table and the exact same `app.analytics` functions as the REST API. Each billable tool call must include its own stable `idempotency_key`; reuse that key when retrying the same call. This stdio demo does not expose a public network MCP transport.

### Local development

Backend, from the repository root:

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
cd backend
alembic upgrade head
uvicorn app.main:app --reload
```

For local SQLite development, leave `DATABASE_URL` unset. For standalone PostgreSQL development, set `DATABASE_URL` to a SQLAlchemy PostgreSQL connection string for your instance.

Frontend, in another terminal:

```sh
cd frontend
npm install
npm run dev
```

Dashboard API requests use a same-origin frontend proxy, so they also work when the dashboard is opened through a forwarded port. For local development, the proxy targets `http://localhost:8000` by default; set `API_PROXY_URL` on the frontend server to use a different backend. Docker Compose configures the proxy to target the backend container.

Focused backend tests:

```sh
cd backend
pytest -q
```

Frontend UI tests:

```sh
cd frontend
npm test
```

### CSV format and assumptions

Required header columns:

```csv
customer_id,customer_name,revenue,infrastructure_cost,ai_api_cost,storage_cost,processing_cost,usage_units
```

- CSV may include an optional three-letter ISO `currency` column. It defaults to `USD`; each analysis must use one currency, and mixed-currency datasets are rejected rather than incorrectly summed. Currency conversion is not performed. Metered product rates remain configured in USD.
- All costs and revenue are assumed to use the same currency, period, and consistent accounting basis.
- Each numeric value must be finite and non-negative. Invalid/negative records are skipped and listed in `issues`; an empty `customer_id` is invalid.
- Exact duplicate normalized rows are skipped. Multiple non-identical rows with the same `customer_id` are summed into one customer record; the first customer name is retained.
- Total variable cost is the sum of infrastructure, AI API, storage, and processing costs. Contribution margin is revenue minus that cost.
- For zero revenue, margin percentage and cost-to-revenue ratio are `null`; for zero usage, per-unit figures are `null`.
- Profitability classification is deterministic: negative margin is `loss-making`; otherwise margin percentage below 20% is `low-margin`; remaining accounts are `profitable`. Zero-revenue accounts with non-negative margin are shown as profitable but have an undefined margin percentage.
- Leakage rules are deterministic: high cost-to-revenue is above 80%; low margin is below 20%; high usage is at or above the nearest-rank 75th percentile of usage in the analyzed dataset. Cost categories are ranked by their actual summed costs.
- Upload limit: 5 MiB and 10,000 rows. Uploaded CSV files are processed in memory and are not retained separately.

### REST API

Analytics, usage, and billing routes accept either `X-API-Key` or the authenticated dashboard session cookie. Login is required to use the dashboard; the Stripe webhook uses signature verification instead. Billable requests require a unique `Idempotency-Key`. Errors use a structured `error` object and API responses include `X-Request-ID`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/auth/login` | Sign in with the configured dashboard account; sets an HttpOnly session cookie |
| `GET` | `/api/v1/auth/me` | Return the current dashboard identity |
| `POST` | `/api/v1/auth/logout` | Clear the current dashboard session cookie |
| `GET` | `/api/v1/auth/api-keys` | List the tenant's API keys (dashboard session required) |
| `POST` | `/api/v1/auth/api-keys` | Create an API key; secret is returned once (dashboard session required) |
| `DELETE` | `/api/v1/auth/api-keys/{key_id}` | Revoke a tenant-owned API key |
| `POST` | `/api/v1/auth/sessions/revoke` | Revoke all dashboard sessions |
| `POST` | `/api/v1/analyze/customers` | Upload and analyze a CSV (`multipart/form-data`, field `file`) |
| `GET` | `/api/v1/analyses/{analysis_id}` | Retrieve a tenant-owned analysis |
| `GET` | `/api/v1/analyses/{analysis_id}/customers?page=1&page_size=50` | Paginated customer results |
| `GET` | `/api/v1/analyses/{analysis_id}/summary` | Analysis totals |
| `POST` | `/api/v1/analyze/leakage` | Generate a billable leakage report with `{"analysis_id":"..."}` |
| `POST` | `/api/v1/analyze/pricing-simulation` | Simulate pricing for an analysis or supplied customers |
| `GET` | `/api/v1/usage` | Recent internal usage ledger |
| `GET` | `/api/v1/billing` | Usage totals and recorded Stripe subscription/payment events |
| `POST` | `/api/v1/billing/checkout` | Create Stripe Checkout session |
| `POST` | `/api/v1/billing/webhook` | Verify and process Stripe webhook events |
| `GET` | `/api/v1/pricing` | Illustrative operation rates |

Example CSV request:

```sh
curl -X POST http://localhost:8000/api/v1/analyze/customers \
  -H 'X-API-Key: mp_demo_key_change_me' \
  -H 'Idempotency-Key: demo-csv-001' \
  -F 'file=@sample-data/customers.csv'
```

Illustrative pricing defaults are $0.05 per customer analyzed (including one-customer unit economics), $0.25 per pricing simulation, and $1.00 per leakage report. They are configuration examples, not validated market prices. A failed operation does not write a usage event; a retry with the same tenant, operation, idempotency key, and payload returns its prior result. Reusing the key with a different operation or payload returns HTTP 409.

### Stripe test mode

Set the following environment values in `.env` before starting Compose:

- `STRIPE_SECRET_KEY`: Stripe test-mode secret key.
- `STRIPE_WEBHOOK_SECRET`: webhook signing secret for local or deployed endpoint `/api/v1/billing/webhook`.
- `STRIPE_PRICE_ID`: ID of a recurring Stripe test price configured for the subscription.
- `STRIPE_METER_EVENT_NAME`: event name matching the Stripe meter; default `marginpulse_usage`.
- `CUSTOMER_ANALYSIS_UNIT_PRICE`, `PRICING_SIMULATION_PRICE`, and `LEAKAGE_REPORT_PRICE`: configurable illustrative USD rates; defaults are `0.05`, `0.25`, and `1.00`.

Configure `STRIPE_PRICE_ID` as a recurring metered price of $0.01 per usage unit, and create a meter with a `stripe_customer_id` payload field and matching event name. The meter event value is billable cents (for example, $0.05 usage is sent as 5 units); configured rates must be whole cents. Checkout creates a customer linked to the internal tenant. Successful billable operations are written to the internal ledger and outbox in the same database transaction. A background worker sends queued meter events with stable identifiers and retries failures. Without Stripe credentials the outbox remains pending and the UI/API indicates that Stripe is not configured; no external transaction is claimed.

Webhook event IDs are persisted uniquely to avoid duplicate processing. Subscription status, payment status, current period end, and invoice summaries/links are available in the dashboard. The implementation does not automatically grant/revoke product entitlements based on subscription state, reconcile invoice line items against meter events, or include a customer portal.

### Production hardening / MVP boundaries

- The dashboard uses an MVP signed-cookie session with a demo account. Replace demo credentials and session secret, use HTTPS with `COOKIE_SECURE=true`, and add a real identity provider and secure tenant provisioning before production. Dashboard sessions can be invalidated using the session-revocation control.
- API keys can be created, listed, and revoked in the dashboard. Secrets are returned once and stored as SHA-256 digests; use dedicated secure provisioning and recovery for production.
- The default in-process rate limiter is not shared across workers and is not a substitute for gateway-level rate limiting.
- Development applies Alembic migrations at API startup. For production, set `APP_ENV=production`, `AUTO_MIGRATE=false`, `COOKIE_SECURE=true`, and an HTTPS `DASHBOARD_ORIGIN`; use strong non-default API key, dashboard password, session secret, and PostgreSQL password values. The app rejects production settings that violate these requirements. Run `docker compose run --rm backend alembic upgrade head` as a deployment step before starting the API.
- Production still requires a secure tenant/user provisioning process and external Stripe test-mode credentials. The configured user/API key are bootstrap credentials for the configured tenant, not a self-service organization signup flow.
- PostgreSQL is the Compose database. SQLite is the local no-configuration development default.
- Usage accounting uses illustrative rates and does not include taxes, refunds, proration, payment retry management, or currency conversion.
- Sensitive fields are not sent to frontend analytics; uploaded customer business data is stored in the database with tenant-scoped API access.
