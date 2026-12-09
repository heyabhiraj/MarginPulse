# Architecture and operational flow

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

Dashboard passwords are scrypt-hashed and the login endpoint issues a signed eight-hour HttpOnly/SameSite=Lax cookie. REST API keys are stored as SHA-256 digests and can also authenticate API routes. Both authentication methods resolve to an internal tenant ID; analysis, usage, billing, and session lookups scope reads to that tenant.

The demo applies Alembic migrations during API startup and seeds one configured demo key and user. This is intentionally convenient for local Compose use; production deployments should use separate migration jobs, strong secrets, secure key/user provisioning, HTTPS-only cookies, shared rate limiting, and session revocation.
