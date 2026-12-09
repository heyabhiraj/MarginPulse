# MarginPulse

MarginPulse is a demonstrable, usage-based profitability analytics MVP for international SaaS and API businesses. It provides a shared Python analytics service through a FastAPI REST API and FastMCP tools, with a Next.js dashboard, PostgreSQL persistence, an internal usage ledger, and an optional Stripe Billing integration.

The sample dashboard data and rates are illustrative only. No Stripe charge, customer trend, or statistical significance is fabricated. A locally configured demo API key is used for development; configure real tenant keys and dashboard authentication before production deployment.

## What works in the MVP

- Upload customer CSV data and calculate revenue, variable cost, contribution margin and percentage, per-usage unit economics, and a deterministic profitability classification.
- Reject invalid and negative numeric records, skip exact duplicate rows, aggregate valid rows with the same customer ID, and safely represent ratios when revenue or usage is zero.
- Find negative margins, customer cost-to-revenue ratios above 80%, high-usage accounts with margins below 20%, and rank the observed cost categories.
- Simulate a price increase from 0% to 500%, assuming constant usage and costs (no churn or demand elasticity model).
- Persist analysis data with tenant scoping, hashed API keys, request IDs, a basic per-process rate limit, idempotency keys, an internal usage ledger, and a transactional Stripe meter outbox.
- Serve REST API documentation at `/docs`, expose four shared analytics operations through MCP, and show sample insights and uploaded analysis in the dashboard.
- Create Stripe Checkout sessions and verify/idempotently record Stripe webhooks when Stripe test credentials and a recurring Stripe price are configured. Meter delivery is retried from the outbox.

## Quick start (Docker Compose)

Requirements: Docker with the Compose plugin.

```sh
cp .env.example .env
docker compose up --build
```

Open:

- Dashboard: <http://localhost:3000>
- API docs: <http://localhost:8000/docs>
- Health check: <http://localhost:8000/health>

The default development API key is `mp_demo_key_change_me`; the dashboard demo login is `owner@example.com` / `mp_demo_password_change_me`. Replace these, `SESSION_SECRET`, and `POSTGRES_PASSWORD` before exposing the service. API keys are hashed into the database; dashboard passwords use scrypt, and successful login issues an eight-hour signed HttpOnly, SameSite=Lax cookie. The configured demo user and key belong to `DEMO_CUSTOMER_ID`; configure one key/user per tenant using a secure provisioning mechanism before production use.

To run MCP over stdio in a separate terminal:

```sh
docker compose --profile mcp run --rm mcp
```

MCP uses the same database/API key table and the exact same `app.analytics` functions as the REST API. Configure an MCP client to launch the command above, and provide `MCP_API_KEY` in its process environment (or pass the key as a tool argument). Each billable tool call must include its own stable `idempotency_key`; reuse that key when retrying the same call. This stdio demo does not expose a public network MCP transport.

## Local development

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

The UI defaults to the demo backend URL `http://localhost:8000`; override it with `NEXT_PUBLIC_API_URL` if needed.

Focused backend tests:

```sh
cd backend
pytest -q
```

## CSV format and assumptions

Required header columns:

```csv
customer_id,customer_name,revenue,infrastructure_cost,ai_api_cost,storage_cost,processing_cost,usage_units
```

- All costs and revenue are assumed to use a single currency (USD in the demo), in the same period and on a consistent accounting basis. Currency conversion and period normalization are not performed.
- Each numeric value must be finite and non-negative. Invalid/negative records are skipped and listed in `issues`; an empty `customer_id` is invalid.
- Exact duplicate normalized rows are skipped. Multiple non-identical rows with the same `customer_id` are summed into one customer record; the first customer name is retained.
- Total variable cost is the sum of infrastructure, AI API, storage, and processing costs. Contribution margin is revenue minus that cost.
- For zero revenue, margin percentage and cost-to-revenue ratio are `null`; for zero usage, per-unit figures are `null`.
- Profitability classification is deterministic: negative margin is `loss-making`; otherwise margin percentage below 20% is `low-margin`; remaining accounts are `profitable`. Zero-revenue accounts with non-negative margin are shown as profitable but have an undefined margin percentage.
- Leakage rules are deterministic: high cost-to-revenue is above 80%; low margin is below 20%; high usage is at or above the nearest-rank 75th percentile of usage in the analyzed dataset. Cost categories are ranked by their actual summed costs.
- Upload limit: 5 MiB and 10,000 rows. Uploaded CSV files are processed in memory and are not retained separately.

## REST API

Analytics, usage, and billing routes accept either `X-API-Key` or the authenticated dashboard session cookie. Login is required to use the dashboard; the Stripe webhook uses signature verification instead. Billable requests require a unique `Idempotency-Key`. Errors use a structured `error` object and API responses include `X-Request-ID`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/auth/login` | Sign in with the configured dashboard account; sets an HttpOnly session cookie |
| `GET` | `/api/v1/auth/me` | Return the current dashboard identity |
| `POST` | `/api/v1/auth/logout` | Clear the current dashboard session cookie |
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

## Stripe test mode

Set the following environment values in `.env` before starting Compose:

- `STRIPE_SECRET_KEY`: Stripe test-mode secret key.
- `STRIPE_WEBHOOK_SECRET`: webhook signing secret for local or deployed endpoint `/api/v1/billing/webhook`.
- `STRIPE_PRICE_ID`: ID of a recurring Stripe test price configured for the subscription.
- `STRIPE_METER_EVENT_NAME`: event name matching the Stripe meter; default `marginpulse_usage`.
- `CUSTOMER_ANALYSIS_UNIT_PRICE`, `PRICING_SIMULATION_PRICE`, and `LEAKAGE_REPORT_PRICE`: configurable illustrative USD rates; defaults are `0.05`, `0.25`, and `1.00`.

Configure `STRIPE_PRICE_ID` as a recurring metered price of $0.01 per usage unit, and create a meter with a `stripe_customer_id` payload field and matching event name. The meter event value is billable cents (for example, $0.05 usage is sent as 5 units); configured rates must be whole cents. Checkout creates a customer linked to the internal tenant. Successful billable operations are written to the internal ledger and outbox in the same database transaction. A background worker sends queued meter events with stable identifiers and retries failures. Without Stripe credentials the outbox remains pending and the UI/API indicates that Stripe is not configured; no external transaction is claimed.

Webhook event IDs are persisted uniquely to avoid duplicate processing. This starter records subscription/payment event status, but does not yet implement a complete entitlement lifecycle, invoice reconciliation UI, customer portal, or production-ready multi-key administration.

## Production hardening / MVP boundaries

- The dashboard uses an MVP signed-cookie session with a demo account. Replace demo credentials and session secret, use HTTPS with `COOKIE_SECURE=true`, and add a real identity provider/session revocation and secure per-tenant provisioning before production.
- The default in-process rate limiter is not shared across workers and is not a substitute for gateway-level rate limiting.
- The Alembic initial migration is applied automatically at API startup for convenient demo setup. Use managed migrations and disable automatic upgrades as part of production hardening.
- PostgreSQL is the Compose database. SQLite is the local no-configuration development default.
- Usage accounting uses illustrative rates and does not include taxes, refunds, proration, payment retry management, or currency conversion.
- Sensitive fields are not sent to frontend analytics; uploaded customer business data is stored in the database with tenant-scoped API access.
