# MarginPulse Self-Serve MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let any SaaS company register, connect its own Stripe test key, build a usage plan in minutes, tokens, requests or a custom unit, send usage with its own costs, and get the same margin floor, Deal Desk, verified invoices and audit chain Aurva has, with the seeded Aurva journey unchanged.

**Architecture:** Evolve the existing FastAPI + SQLAlchemy + Next.js app in place. A new `tenants` table owns each company's encrypted Stripe key, unit and event cursor; every Stripe call goes through a gateway resolved per tenant (stored key → own `LiveStripeGateway`, seeded → platform key, self-serve without key → 409). Self-serve tenants receive Stripe events by a per-tenant event pull in the worker; Aurva stays on webhooks. Tier prices move to integer micros per display unit with Stripe's per-line half-up rounding, so whole-cent plans compute exactly as before.

**Tech Stack:** Python 3.12, FastAPI 0.121.3, SQLAlchemy 2.0.44, Alembic 1.17.2, stripe-python 14.0.1 (API 2025-11-17.clover), cryptography 51.0.1 (Fernet), pytest 9.0.1; Next.js 15.5.29, React 19.2.0, Vitest; Node `node --test` for the Node SDK.

**Spec:** `docs/superpowers/specs/2026-12-10-marginpulse-self-serve-design.md` (builds on `docs/superpowers/specs/2026-12-09-marginpulse-margin-guard-design.md` rules R1–R5 and API §9, and `docs/superpowers/specs/2026-12-09-marginpulse-ux-design.md` screens, tokens and copy §7). Sandbox facts: `docs/spike-notes.md` (the "Self-serve spike (T0)" section is binding).

## Global Constraints

- Money is integers only: **cents** for prices/revenue, **micros** (1 USD = 1,000,000) for costs and tier prices (`unit_amount_micros`), **bps** for percentages. Never `float` for money; `Decimal` only to format strings.
- Rounding of a tier line to cents: **per tier line, half up** (`(2n + d) // (2d)` in integers), invoice total = sum of rounded lines (spike T0 Q1). Whole-cent plans must give byte-identical results to today.
- Backend runs on the Python 3.12 venv `.venv`: `python3.12 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt`; tests `cd backend && ../.venv/bin/python -m pytest -q`.
- stripe-python **14.0.1**, API version **2025-11-17.clover** (`STRIPE_API_VERSION`). Only `backend/app/stripe_gateway.py` imports `stripe`. Event handlers read only ids, `customer`, `metadata` and alert fields from event payloads and re-fetch objects with the pinned client (pulled events carry the account's default API version, spike T0 Q3).
- FastAPI / SQLAlchemy 2 / Alembic: new migrations in `backend/migrations/versions/`, SQLite-safe (`op.batch_alter_table`), each with a working `downgrade`; chain `0006_margin_guard → 0007_tenants → 0008_units_micros → 0009_usage_ledger → 0010_invoice_collection → 0011_invoice_footer → 0012_usage_alerts → 0013_deal_quotes`.
- One new backend runtime dependency only: `cryptography==51.0.1` (Fernet; already installed transitively, now pinned). No new frontend dependencies.
- Next.js 15.5 / React 19; frontend tests run on Node ≥ 24.15: `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test`.
- Stripe keys: **test mode only** (`sk_test_…`, `rk_test_…`). Any key containing `_live_` is rejected with exactly "MarginPulse only accepts test-mode keys." Keys are stored Fernet-encrypted under `MARGINPULSE_SECRET_KEY` (lives only in `.env`), decrypted only to build a gateway, and never appear in responses, logs, errors, audit details, the frontend or the SDKs.
- Every new query is tenant-scoped (`tenant_id` filter); an id belonging to another tenant answers 404. Stripe objects from events are mapped to a tenant before anything acts on them.
- Seeded Aurva is byte-identical: same amounts, statuses, chain hashes, policy explanations, setup copy and API fields (fields may be added, none renamed). The only Aurva-visible addition is the (A) verified footer on invoices it finalizes. `make rehearse` must still print `REHEARSAL OK` (Task 26).
- New-company policy defaults: `enforcement_mode="shadow"`, `floor_bps=2500`, `at_risk_band_bps=500`, `notice_days=14` (other policy columns keep their model defaults and are read per display unit).
- Units (spec §4): `minutes` per 1, suffix "/min"; `tokens` per 1000, "/1K tokens"; `requests` per 1, "/request"; `custom` per 1, "/<label>". One unit and one meter per company. Self-serve meter event name `mp_usage_<tenant id with every char outside [a-z0-9_] replaced by _>`; seeded tenants keep `voice_minutes`.
- Limits: ≤ 500 events per `POST /usage`; 1–3 plans per company; ≤ 20 event types per `Event.list` (spike T0 Q6).
- Extras are feature-flagged: settings `feature_cancel_at_source`, `feature_usage_alerts`, `feature_quotes` (env `FEATURE_CANCEL_AT_SOURCE`, …; default `true` once the owning task lands), surfaced as `me.tenant.features.{cancel_at_source, usage_alerts, quotes}`. Flag off → the extra's routes answer 404 and its UI is hidden. Cut rule: Saturday 18:00 IST, anything not reviewed and green ships flagged off.
- UI copy follows UX spec §7 (status = icon + label, U+2212 for negatives, 3 decimals for per-minute prices); quoted strings in this plan are exact.
- Never read, print or commit `.env` or any key. Live Stripe calls only in Tasks 25–26 (T0 is done). Test mode only.
- Commits: on branch `feat/self-serve`, pathspec only (`git add <paths>` then `git commit … -- <paths>`), never `git add -A`; never commit `Ref_document/`, `.DS_Store` or `.env`. Every message ends with the trailer line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (second `-m`).
- Tracks: one writer per track. `backend` covers `backend/`, `sdk/`, `mcp-server/`, `Makefile`, `.env.example`, `README.md`; `frontend` covers `frontend/`. A task starts only when every task on its `Depends on:` line is merged.

## Review Focus

1. **A tenant's Stripe key used for another tenant's work** (request dependency or worker tick picks the wrong gateway) → expected: each request and each worker step uses only the principal's / row's tenant key. Tests: Task 3 `test_request_uses_principals_tenant_key`; Task 9 `test_tick_all_sends_each_tenants_batches_with_its_own_gateway`.
2. **Event pull hits a failing event mid-page, or an event that belongs to another tenant on a shared Stripe account** → expected: cursor stops before the failing event, it is retried first next tick, later events are not skipped; a foreign event is ignored and not recorded, so its owner still processes it. Tests: Task 11 `test_failing_event_stops_page_and_is_retried_next_tick`, `test_foreign_tenant_event_is_ignored_and_not_recorded`.
3. **Token decimal tiers drift from Stripe by 1¢** (rounding total instead of per line, banker's rounding, float) → expected: our charge equals Stripe's for the spike table; a 1¢ difference holds the invoice. Tests: Task 5 `test_token_tiers_round_half_up_per_line`; Task 13 `test_token_invoice_one_cent_drift_held`.
4. **Seeded Aurva regressions** (voice chain hashes, whole-cent amounts, setup copy, webhook path) → expected: identical results. Tests: Task 5 `test_whole_cent_plans_byte_identical`; Task 8 `test_voice_call_payload_unchanged`; Task 6 `test_setup_status_aurva_strings_unchanged`; Task 26 live `make rehearse`.
5. **A self-serve tenant without a key hits a Stripe route or the worker** → expected: 409 "Connect Stripe first" on every Stripe-dependent route, its usage stays unclaimed, nothing falls back to the platform key. Tests: Task 3 `test_stripe_routes_409_for_selfserve_without_key` (parametrized over every Stripe route); Task 9 `test_tick_all_skips_selfserve_without_key`.

---

## File Structure

```
backend/app/
  models.py            MOD  Tenant; columns on PricingPlan, Call, InvoiceVerification, EndCustomer, DealRequest
  crypto.py            NEW  Fernet encrypt/decrypt under MARGINPULSE_SECRET_KEY
  tenants.py           NEW  ensure_tenant, tenant ids, tenant_summary (for /auth/me), FEATURES
  accounts.py          NEW  register company, team members
  gateways.py          NEW  per-tenant gateway resolution + FastAPI dependencies
  connection.py        NEW  connect / disconnect / status of a tenant's Stripe key
  units.py             NEW  UnitSpec per unit, billable units, meter event name
  money.py             MOD  micros tiers, per, half-up per line, Stripe decimal strings
  plans.py             NEW  plan builder → tenant Stripe (meter, product, prices), edit/archive
  usage.py             NEW  POST /usage validation + ledger rows
  event_pull.py        NEW  per-tenant Stripe event pull with cursor
  customers.py         NEW  Add customer (net-30), portal link (B)
  reconcile.py         NEW  (C) reconciliation + cancel at source
  alerts.py            NEW  (D) usage alerts
  quotes.py            NEW  (F) Stripe quotes for applied deals
  stripe_gateway.py    MOD  build_gateway, new gateway methods, InvoiceInfo fields
  webhooks.py          MOD  process_event (dedupe + tenant guard), handle_event(tenant_id)
  metering.py, worker.py, margin.py, policy.py, deals.py, verification.py, catalog.py, chain.py, calls.py, demo.py, main.py, config.py   MOD
  routers/{accounts,stripe_connection,plans,usage,customers}.py   NEW; routers/{setup,margin,invoices,deals,demo,audit}.py MOD
backend/migrations/versions/0007_tenants.py … 0013_deal_quotes.py   NEW
backend/scripts/rehearse_selfserve.py   NEW
backend/tests/test_{tenants,accounts,gateways,stripe_connection,units,plans,usage,event_pull,customers,isolation,reconcile,alerts,quotes,rehearse_selfserve}.py   NEW (+ additions to existing test files)
sdk/python/marginpulse.py, sdk/node/marginpulse.{mjs,d.ts}, sdk/README.md   MOD record_usage / recordUsage
mcp-server/server.py   MOD per-tenant gateway, unit-aware margin
frontend/src/lib/{types,format,units,plans,api}.ts   MOD/NEW
frontend/src/components/{TierEditor}.tsx NEW; AppShell, MathCard, CostMixBar, StatusPill, DemoConsole MOD
frontend/src/app/register/page.tsx, app/dashboard/{plans,onboarding}/**   NEW
frontend/src/app/dashboard/{_pulse,deals,invoices,setup}/**   MOD
Makefile, .env.example, README.md   MOD
```

## Task Index

| # | Task | Track | Depends on | Cut |
|---|---|---|---|---|
| 0 | Live Stripe spike (T0) — DONE `c4cde57` | backend | — | no |
| 1 | Tenants table, Fernet secrets, seeded rows | backend | 0 | no |
| 2 | Registration, team, tenant-aware `/auth/me` | backend | 1 | no |
| 3 | Per-tenant Stripe gateway resolution | backend | 1 | no |
| 4 | Connect Stripe (`/stripe/connection`) | backend | 3 | no |
| 5 | Units and micros tiers (money + migration 0008) | backend | 1 | no |
| 6 | Plan builder → tenant Stripe, plans API | backend | 4, 5 | no |
| 7 | Frontend unit foundation + Plans screen | frontend | 2, 4, 6 | no |
| 8 | Usage endpoint, ledger columns, chain, SDK `record_usage` | backend | 5 | no |
| 9 | Metering per tenant, per-tenant worker loop | backend | 3, 8 | no |
| 10 | Margin and R1 per display unit | backend | 5, 8 | no |
| 11 | Event pull for self-serve tenants | backend | 3, 9 | no |
| 12 | Customers per tenant: Checkout per plan, Add customer (net-30), import | backend | 6, 11 | no |
| 13 | Verification per tenant + send-invoice (G), isolation suite | backend | 9, 10, 11, 12 | no |
| 14 | Register page, sign-in link, Team card | frontend | 2, 7 | no |
| 15 | Onboarding wizard | frontend | 4, 6, 7, 8, 12, 14 | no |
| 16 | Unit labels everywhere, Sent / due, seeded-only Demo console | frontend | 7, 10, 13, 15 | no |
| 17 | (A) Verified footer + (B) Customer Portal — backend | backend | 12, 13 | no |
| 18 | (A) + (B) UI | frontend | 16, 17 | no |
| 19 | (C) Cancel at source — backend | backend | 9, 13 | CUT ORDER: 3 |
| 20 | (C) Cancel at source — UI | frontend | 16, 19 | CUT ORDER: 3 |
| 21 | (D) Usage alerts — backend | backend | 6, 11 | CUT ORDER: 2 |
| 22 | (D) Usage alerts — UI | frontend | 16, 21 | CUT ORDER: 2 |
| 23 | (F) Quotes — backend | backend | 3, 6 | CUT ORDER: 1 |
| 24 | (F) Quotes — UI | frontend | 16, 23 | CUT ORDER: 1 |
| 25 | Self-serve rehearsal (`make rehearse-selfserve`, live) | backend | 1–13, 17, 19*, 21*, 23* | no |
| 26 | Aurva regression (`make rehearse`, live) + full test pass | backend | 25 and every merged frontend task | no |

`*` only when that extra was not cut; the rehearsal skips the steps of a flag-off extra. Cut order (spec §12): F (Tasks 23–24) first, then D (21–22), then C (19–20). Migrations 0012/0013 belong to D/F, so cutting in this order never leaves a dangling `down_revision`.

---

### Task 0: Live Stripe spike (T0) — DONE

**Track:** backend · **Depends on:** — · **Status:** complete in commit `c4cde57` (`backend/scripts/spike_selfserve.py`, `docs/spike-notes.md` § "Self-serve spike (T0)"). Nothing left to do; this table is how its findings change later tasks.

| Finding (spike-notes Q) | Decision | Changes |
|---|---|---|
| Q1 decimal tiers: one invoice line per tier with usage, zero-amount lines possible, rounding per line half up | `line_cents` half up per tier; verifier sums tier lines and tolerates 0¢ lines | Task 5, Task 13 |
| Q2 meter event adjustment `type=cancel`: summaries update in ~40–66 s; a cancel after the draft exists does not change the draft until finalize | Offer "Cancel at source" only before the period closes; tell the user Stripe takes ~90 s to reflect it | Task 19, Task 20 |
| Q3 billing alerts available; `usage_threshold.{gte, meter, recurrence:"one_time", filters:[{type:"customer", customer}]}`; `billing.alert.triggered` ~54 s later with `customer`, `value`, `alert.id`; event `api_version` is the account default | Keep D; read only those fields; banner copy never promises real time | Task 11, Task 21, Task 22 |
| Q4 quotes accept metered prices + coupon; `quotes.pdf(id)` stream `.io.read()`; one transient `APIError` | No fee-only fallback; backend proxies the PDF and retries once on `APIError` | Task 23 |
| Q5 portal: no configuration by default; create (invoice history + payment method update) becomes default; cannot be deactivated | Create on first portal use, list first (spec §6 wording; avoids touching accounts that never use B) | Task 17 |
| Q6 `Event.list` newest first, `starting_after` pages older, ≤ 20 `types` | Collect every page, reverse, process oldest first, move cursor per event | Task 11 |
| Q7 `footer` + `custom_fields` survive finalize; send-invoice drafts auto-finalize unless held; `hosted_invoice_url` only after finalize | Hold before editing; store `hosted_invoice_url`/`due_date` from the finalize/send response | Task 13, Task 17 |
| Q8 restricted keys may get 403 on `Account.retrieve()` | Fall back to `billing.meters.list(limit=1)`; account name from an optional user label; "Account" read is optional in the permissions hint | Task 4, Task 15 |

---
### Task 1: Tenants table, Fernet secrets, seeded rows

**Track:** backend · **Depends on:** 0

**Files:**
- Modify: `backend/app/models.py` (add `Tenant`), `backend/app/config.py`, `backend/app/main.py` (`initialize_database`), `backend/app/catalog.py` (`ensure_catalog`), `backend/requirements.txt`, `.env.example`, `Makefile` (`dev`), `README.md` (self-serve secret section), `backend/tests/conftest.py`
- Create: `backend/migrations/versions/0007_tenants.py`, `backend/app/crypto.py`, `backend/app/tenants.py`
- Test: `backend/tests/test_tenants.py`

**Interfaces:**
- Produces (model `Tenant`, table `tenants`): `id String(100) PK`, `name String(200)`, `source String(20)` (`"seeded"`|`"self_serve"`), `stripe_key_enc Text NULL`, `stripe_account_id String(100) NULL`, `stripe_account_name String(200) NULL`, `stripe_connected_at DateTime(tz) NULL`, `usage_unit String(20) NULL` (`minutes|tokens|requests|custom`; NULL until a self-serve company picks one), `unit_label String(50) NULL`, `event_cursor String(200) NULL` (`"<created>:<event id>"`), `created_at DateTime(tz)`.
- Produces (`crypto.py`): `class SecretKeyMissing(RuntimeError)`, `class SecretUnreadable(RuntimeError)`, `encrypt_secret(plaintext: str) -> str`, `decrypt_secret(token: str) -> str`.
- Produces (`tenants.py`): `ensure_tenant(db, tenant_id: str, *, name: str | None = None, source: str = "seeded", usage_unit: str | None = "minutes") -> Tenant` (idempotent, adds to session, no commit; never changes an existing row's source/unit).
- Produces (settings): `marginpulse_secret_key: str | None = None` (production requires it), `demo_company_name: str = "Aurva Voice"`.
- Produces (tests): autouse fixture `secret_key` setting `settings.marginpulse_secret_key` to a fixed `Fernet.generate_key()` value; `tenant` fixture also adds `Tenant(id="aurva", name="Aurva Voice", source="seeded", usage_unit="minutes")`.

- [ ] **Step 1: Write the failing tests** (`test_tenants.py`)

```python
def test_migration_0007_backfills_tenants(tmp_path, monkeypatch):
    # upgrade to 0006_margin_guard; insert dashboard_users(customer_id="aurva"), api_keys(customer_id="legacy"),
    # end_customers(tenant_id="aurva"); upgrade head
    assert {(r.id, r.source, r.usage_unit) for r in rows} == {("aurva", "seeded", "minutes"), ("legacy", "seeded", "minutes")}

def test_migration_0007_downgrade_roundtrip(tmp_path, monkeypatch):
    # upgrade head → downgrade 0006_margin_guard → "tenants" absent → upgrade head again

def test_encrypt_roundtrip_hides_key():
    enc = encrypt_secret("sk_test_abc123XYZ")
    assert "sk_test" not in enc and decrypt_secret(enc) == "sk_test_abc123XYZ"

def test_missing_secret_key_raises(monkeypatch):   # settings key None → SecretKeyMissing on encrypt and decrypt
def test_rotated_secret_key_cannot_decrypt(monkeypatch):   # encrypt, swap key → SecretUnreadable

def test_ensure_catalog_creates_seeded_tenant_row(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="aurva")
    t = db.get(Tenant, "aurva")
    assert (t.source, t.usage_unit, t.stripe_key_enc) == ("seeded", "minutes", None)

def test_production_requires_marginpulse_secret_key():   # Settings(app_env="production", …secure values…, marginpulse_secret_key=None) raises ValueError
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_tenants.py -v` · Expected: FAIL (`ImportError: app.crypto`, no `tenants` table).

- [ ] **Step 3: Implement model, `crypto.py`, `tenants.ensure_tenant`.** Fernet from `settings.marginpulse_secret_key` (built per call, so tests can swap the key); `InvalidToken` → `SecretUnreadable`; error messages never include the plaintext or token.

- [ ] **Step 4: Write migration `0007_tenants.py`** (`revision="0007_tenants"`, `down_revision="0006_margin_guard"`): create `tenants`; back-fill one row per distinct id in `dashboard_users.customer_id ∪ api_keys.customer_id ∪ margin_policies.tenant_id ∪ end_customers.tenant_id ∪ pricing_plans.tenant_id ∪ calls.tenant_id` with `name=id`, `source="seeded"`, `usage_unit="minutes"`, `created_at=now`. Downgrade drops the table.

- [ ] **Step 5: Wire seeds and ops.** `ensure_catalog` calls `ensure_tenant(db, tenant_id, name=settings.demo_company_name if tenant_id == settings.demo_customer_id else None)` before its commit; `initialize_database` calls `ensure_tenant(db, settings.demo_customer_id, name=settings.demo_company_name)`. Pin `cryptography==51.0.1`. `.env.example`: `MARGINPULSE_SECRET_KEY=` with the comment `# generate: .venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  — rotating it invalidates stored Stripe keys; companies must reconnect`. Makefile `dev`: after the `STRIPE_SECRET_KEY` check add `if [ -z "$$MARGINPULSE_SECRET_KEY" ]; then echo "MARGINPULSE_SECRET_KEY missing in .env (see .env.example)"; exit 1; fi`. README: three lines on generating and rotating the key.

- [ ] **Step 6: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.

- [ ] **Step 7: Commit**

```bash
git add backend/app/models.py backend/app/config.py backend/app/main.py backend/app/catalog.py backend/app/crypto.py backend/app/tenants.py backend/migrations/versions/0007_tenants.py backend/requirements.txt backend/tests/conftest.py backend/tests/test_tenants.py .env.example Makefile README.md
git commit -m "feat: tenants table with encrypted Stripe key storage" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/models.py backend/app/config.py backend/app/main.py backend/app/catalog.py backend/app/crypto.py backend/app/tenants.py backend/migrations/versions/0007_tenants.py backend/requirements.txt backend/tests/conftest.py backend/tests/test_tenants.py .env.example Makefile README.md
```

---

### Task 2: Registration, team, tenant-aware `/auth/me`

**Track:** backend · **Depends on:** 1

**Files:**
- Create: `backend/app/accounts.py`, `backend/app/routers/accounts.py`
- Modify: `backend/app/tenants.py` (`new_tenant_id`, `tenant_summary`, `FEATURES`), `backend/app/deps.py` (`require_feature`), `backend/app/main.py` (include router; `login_response` helper reused by login and register; `/auth/me` adds `tenant`; rate-limit route set), `backend/app/routers/audit.py` (`KIND_PREFIXES["settings"]` += `"tenant.", "team.", "stripe.", "plan."`)
- Test: `backend/tests/test_accounts.py`

**Interfaces:**
- Consumes: `Tenant`, `ensure_tenant` (Task 1); `require_session`, `require_finance_admin` (`app/deps.py`).
- Produces (`tenants.py`): `FEATURES = ("cancel_at_source", "usage_alerts", "quotes")`; `new_tenant_id(company_name: str) -> str` (lowercase slug of `[a-z0-9]` runs joined by `-`, max 40 chars, + `-` + 4 chars from `[a-z0-9]` via `secrets`; e.g. `acme-legal-x7k2`); `tenant_summary(db, tenant_id: str) -> dict` = `{"id", "name", "source", "usage_unit", "unit_label", "stripe_connected": bool, "stripe_account_id", "features": {name: bool(getattr(settings, f"feature_{name}", False)) for name in FEATURES}}` (a tenant with no row reports `source="seeded"`, `usage_unit="minutes"`). Task 5 adds `per`, `price_suffix`, `singular`, `plural`.
- Produces (`accounts.py`): `register_company(db, *, company_name: str, email: str, password: str, now: datetime) -> DashboardUser`; `add_member(db, *, principal: Principal, email: str, role: str) -> tuple[DashboardUser, str]` (user, temporary password); `list_members(db, tenant_id: str) -> list[DashboardUser]`.
- Produces (HTTP): `POST /api/v1/auth/register` `{company_name (1–100), email, password (≥ 10)}` → 200 `{"user": {"email", "customer_id"}}` + session cookie (same as login); `POST /api/v1/team` (finance admin) `{email, role: "finance_admin"|"deal_desk"}` → 201 `{"email", "role", "temporary_password"}`; `GET /api/v1/team` (session) → `{"members": [{"email", "role", "created_at"}]}`; `GET /api/v1/auth/me` → adds `"tenant": tenant_summary(...)`.
- Produces (`deps.py`): `require_feature(name: str) -> Callable` — a dependency that answers 404 "Not found" when `getattr(settings, f"feature_{name}", False)` is false (used by Tasks 19, 21, 23).
- Produces (rate limit): `LOGIN_LIMITED_ROUTES = {("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/register"), ("POST", "/api/v1/team")}` use `settings.login_rate_limit_per_minute`.

- [ ] **Step 1: Write the failing tests** (`test_accounts.py`, `api` fixture)

```python
def test_register_creates_tenant_user_policy_and_session(api, db):
    r = api.post("/api/v1/auth/register", json={"company_name": "Acme Legal", "email": "Finance@Acme.example", "password": "correct-horse"})
    assert r.status_code == 200 and r.json()["user"]["email"] == "finance@acme.example"
    assert re.fullmatch(r"acme-legal-[a-z0-9]{4}", r.json()["user"]["customer_id"])
    me = api.get("/api/v1/auth/me").json()
    assert me["role"] == "finance_admin" and me["tenant"]["source"] == "self_serve" and me["tenant"]["usage_unit"] is None
    p = db.get(MarginPolicy, me["customer_id"])
    assert (p.enforcement_mode, p.floor_bps, p.at_risk_band_bps, p.notice_days) == ("shadow", 2500, 500, 14)

def test_register_rejects_short_password(api):        # "short-pw1" (9 chars) → 422
def test_register_rejects_duplicate_email(api, tenant): # finance@aurva.example → 409, message "An account with this email already exists."
def test_register_is_rate_limited_like_login(api, monkeypatch):  # login limit 2 → third register → 429

def test_team_add_returns_temporary_password_once(api, tenant):
    api.login("finance@aurva.example")
    r = api.post("/api/v1/team", json={"email": "ops@aurva.example", "role": "finance_admin"})
    assert r.status_code == 201 and len(r.json()["temporary_password"]) >= 16
    members = api.get("/api/v1/team").json()["members"]
    assert len(members) == 3 and all(set(m) == {"email", "role", "created_at"} for m in members)
    assert api.login("ops@aurva.example", r.json()["temporary_password"]).status_code == 200

def test_team_add_requires_finance_admin(api, tenant):   # sales@aurva.example → 403
def test_team_add_duplicate_email(api, tenant):          # sales@aurva.example → 409
def test_team_audit_never_contains_password(api, tenant, db):  # temp password not in any audit details_json
def test_new_teammate_can_approve_override(api, tenant): # blocked deal requested by finance@ → approved by the new finance admin → status "overridden" (R3)
def test_me_reports_seeded_aurva(api, tenant):           # tenant id "aurva", source "seeded", usage_unit "minutes"; set(features) == {"cancel_at_source", "usage_alerts", "quotes"}, all bool
def test_require_feature_404_when_flag_off(api, tenant, monkeypatch):  # a probe route behind require_feature("quotes") → 404 while settings has no feature_quotes
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_accounts.py -v` · Expected: FAIL (404 on `/auth/register`).

- [ ] **Step 3: Implement `tenants.new_tenant_id` / `tenant_summary` and `accounts.py`.** `register_company` lowercases/strips the email, checks uniqueness across all `DashboardUser` rows, creates `Tenant(source="self_serve", usage_unit=None)`, the user (`role="finance_admin"`, `hash_password`), the `MarginPolicy` defaults above, and audit `tenant.registered` `{company_name, email}`; one commit. `add_member` uses `secrets.token_urlsafe(12)` and audits `team.member_added` `{email, role}`.

- [ ] **Step 4: Implement the router and `main.py` changes** (register returns `login_response(user)`; 409 copy as in the test; middleware uses `LOGIN_LIMITED_ROUTES`).

- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/app/accounts.py backend/app/routers/accounts.py backend/app/tenants.py backend/app/deps.py backend/app/main.py backend/app/routers/audit.py backend/tests/test_accounts.py
git commit -m "feat: self-serve registration and team members" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/accounts.py backend/app/routers/accounts.py backend/app/tenants.py backend/app/deps.py backend/app/main.py backend/app/routers/audit.py backend/tests/test_accounts.py
```

---

### Task 3: Per-tenant Stripe gateway resolution

**Track:** backend · **Depends on:** 1

**Files:**
- Create: `backend/app/gateways.py`
- Modify: `backend/app/stripe_gateway.py` (add `build_gateway`, `platform_gateway`; remove `get_gateway`/`get_optional_gateway`; `_live_gateway` `lru_cache(maxsize=64)`), every importer of the old dependencies (`backend/app/routers/{setup,deals,invoices,demo}.py`, `backend/app/main.py` webhook, `backend/app/worker.py`, `mcp-server/server.py`), `backend/tests/conftest.py` (overrides, `selfserve` fixture), `backend/tests/fakes.py` (`kwargs_of`), `backend/tests/{test_setup,test_stripe_gateway}.py` (import paths only)
- Test: `backend/tests/test_gateways.py`

**Interfaces:**
- Consumes: `Tenant`, `decrypt_secret`, `SecretUnreadable` (Task 1); `current_principal` (`app/deps.py`).
- Produces (`stripe_gateway.py`): `build_gateway(api_key: str) -> StripeGateway` (module-level seam tests monkeypatch; returns `_live_gateway(api_key, settings.stripe_api_version)`); `platform_gateway() -> StripeGateway | None` (`settings.stripe_secret_key` or None).
- Produces (`gateways.py`): `gateway_for_tenant(db, tenant_id: str) -> StripeGateway | None` — row with `stripe_key_enc` → `build_gateway(decrypt_secret(enc))`; `source == "self_serve"` without key, or unreadable key → None; seeded or no row → `platform_gateway()`. FastAPI dependencies `get_optional_gateway(principal=Depends(current_principal), db=Depends(get_db)) -> StripeGateway | None`; `get_gateway(...) -> StripeGateway` (None for self-serve → `HTTPException(409, "Connect Stripe first")`; unreadable key → `409, "Reconnect Stripe: the stored key can no longer be read."`; None for seeded → `503, "Stripe is not configured"`); `get_platform_gateway() -> StripeGateway | None` (webhook route).
- Produces (tests): conftest overrides `app.gateways.get_gateway`, `app.gateways.get_optional_gateway`, `app.gateways.get_platform_gateway` with `fake_stripe`; new fixture `selfserve` — tenant `acme-legal-x7k2` (`source="self_serve"`, `usage_unit="tokens"`, no key), users `finance@acme.example` and `ops@acme.example` (both `finance_admin`, password `test-password`), API key `acme-test-key`, shadow `MarginPolicy`, end customer `acme_c1` "Acme Client One" (US, `stripe_customer_id="cus_acme1"`, `stripe_subscription_id="sub_acme1"`, `plan_key="growth"`, period `2026-12-10`→`2027-01-10`); returns `SimpleNamespace(tenant_id, api_key, customer)`. Helper `connect_key(db, tenant_id, key)` stores `encrypt_secret(key)`; `kwargs_of(fake, method) -> dict` in `tests/fakes.py` returns the last recorded kwargs of that method.

- [ ] **Step 1: Write the failing tests** (`test_gateways.py`; these tests pop the conftest overrides of `get_gateway`/`get_optional_gateway` to exercise the real dependency, and monkeypatch `app.stripe_gateway.build_gateway` → `lambda key: fakes.setdefault(key, FakeStripeGateway())`)

```python
def test_tenant_with_key_gets_own_gateway(db, selfserve):      # two self-serve tenants with sk_test_A / sk_test_B → gateway_for_tenant returns fakes["sk_test_A"] / fakes["sk_test_B"]
def test_seeded_tenant_without_key_uses_platform_key(db, tenant, monkeypatch):  # settings.stripe_secret_key="sk_test_platform" → fakes has only that key
def test_selfserve_without_key_gets_none(db, selfserve):       # gateway_for_tenant(db, "acme-legal-x7k2") is None; build_gateway never called

def test_request_uses_principals_tenant_key(api, db, tenant, selfserve):
    # aurva on platform key P, acme connected with sk_test_acme; acme user calls POST /api/v1/setup/sync-stripe
    assert fakes["sk_test_acme"].calls and not fakes["sk_test_platform"].calls

@pytest.mark.parametrize("method,path", STRIPE_ROUTES)   # every route depending on get_gateway at this point:
def test_stripe_routes_409_for_selfserve_without_key(api, selfserve, method, path):   # valid bodies, finance admin session
    # POST /setup/checkout-link, POST /setup/sync-stripe, POST /deals, POST /deals/{id}/approve, POST /deals/{id}/retry,
    # POST /invoices/{id}/recheck|correct|release (later tasks append their routes to STRIPE_ROUTES)
    assert r.status_code == 409 and r.json()["error"]["message"] == "Connect Stripe first"

def test_unreadable_key_asks_to_reconnect_without_echo(api, selfserve, monkeypatch):  # rotate secret → 409 "Reconnect Stripe: …", "sk_" not in body
def test_webhook_uses_platform_gateway(api, tenant):           # existing webhook tests still pass via get_platform_gateway override
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_gateways.py -v` · Expected: FAIL (`app.gateways` missing).

- [ ] **Step 3: Implement `build_gateway`, `platform_gateway`, `gateways.py`.** Log only the tenant id and exception type on an unreadable key.

- [ ] **Step 4: Switch every importer** to `app.gateways`; the webhook route takes `gateway: StripeGateway | None = Depends(get_platform_gateway)` (replacing `_optional_gateway`); `worker._gateway()` returns `platform_gateway()` (Task 9 replaces it); MCP `_gateway(tenant_id)` → `gateway_for_tenant(db, tenant_id)` returning the 409/503 message as `_error(...)`.

- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/app/gateways.py backend/app/stripe_gateway.py backend/app/routers/setup.py backend/app/routers/deals.py backend/app/routers/invoices.py backend/app/routers/demo.py backend/app/main.py backend/app/worker.py mcp-server/server.py backend/tests/conftest.py backend/tests/test_setup.py backend/tests/test_stripe_gateway.py backend/tests/test_gateways.py backend/tests/fakes.py
git commit -m "feat: resolve the Stripe gateway per tenant" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/gateways.py backend/app/stripe_gateway.py backend/app/routers/setup.py backend/app/routers/deals.py backend/app/routers/invoices.py backend/app/routers/demo.py backend/app/main.py backend/app/worker.py mcp-server/server.py backend/tests/conftest.py backend/tests/test_setup.py backend/tests/test_stripe_gateway.py backend/tests/test_gateways.py backend/tests/fakes.py
```

---

### Task 4: Connect Stripe (`/stripe/connection`)

**Track:** backend · **Depends on:** 3

**Files:**
- Create: `backend/app/connection.py`, `backend/app/routers/stripe_connection.py`
- Modify: `backend/app/stripe_gateway.py` (`InvalidStripeKey`, `AccountUnavailable`, `account_summary` adds `"name"`, `check_access`), `backend/tests/fakes.py`, `backend/app/routers/setup.py` (`_stripe_check` for self-serve), `backend/app/main.py` (include router)
- Test: `backend/tests/test_stripe_connection.py`

**Interfaces:**
- Consumes: `build_gateway` (Task 3), `encrypt_secret` (Task 1), `require_finance_admin`, `require_session`.
- Produces (gateway): `class InvalidStripeKey(Exception)` (Stripe `AuthenticationError`), `class AccountUnavailable(Exception)` (Stripe `PermissionError`); `account_summary() -> {"id": str, "name": str | None, "livemode": bool}` (`name` = `business_profile.name` or `settings.dashboard.display_name`); `check_access() -> None` (`billing.meters.list({"limit": 1})`, same exception mapping). Fake: `self.account = {"id": "acct_test", "name": "Test account", "livemode": False}`, `self.account_error: Exception | None`, `self.access_error: Exception | None`.
- Produces (`connection.py`): `connect_stripe(db, *, principal: Principal, api_key: str, account_label: str | None, now: datetime) -> dict`; `disconnect_stripe(db, *, principal: Principal) -> None`; `connection_status(db, tenant_id: str) -> dict`.
- Produces (HTTP): `PUT /api/v1/stripe/connection` (finance admin) `{api_key, account_label?: str ≤ 100}` → `{"account_id", "account_name", "connected_at"}`; `GET /api/v1/stripe/connection` (session) → `{"connected": bool, "account_id", "account_name", "connected_at"}`; `DELETE /api/v1/stripe/connection` (finance admin) → `{"connected": false}`. On connect: `stripe_connected_at=now`, `event_cursor=f"{int(now.timestamp())}:"`; audit `stripe.connected` `{account_id, account_name}` / `stripe.disconnected` `{}`.

- [ ] **Step 1: Write the failing tests** (`test_stripe_connection.py`, monkeypatched `build_gateway` → fake)

```python
@pytest.mark.parametrize("key", ["sk_live_51Habcdefghijkl", "rk_live_51Habcdefghijkl", "pk_live_51Habc"])
def test_live_key_rejected(api, selfserve, key, db):
    r = put_key(api, key)
    assert r.status_code == 400 and r.json()["error"]["message"] == "MarginPulse only accepts test-mode keys."
    assert db.get(Tenant, selfserve.tenant_id).stripe_key_enc is None

def test_malformed_key_rejected(api, selfserve):   # "hello" → 400 "Paste a Stripe secret key (sk_test_…) or restricted key (rk_test_…)."

def test_connect_stores_encrypted_key_and_returns_account(api, selfserve, db):
    fake.account = {"id": "acct_1Acme", "name": "Acme Legal", "livemode": False}
    r = put_key(api, "sk_test_51Habcdefghijkl")
    assert set(r.json()) == {"account_id", "account_name", "connected_at"} and r.json()["account_id"] == "acct_1Acme"
    t = db.get(Tenant, selfserve.tenant_id)
    assert decrypt_secret(t.stripe_key_enc) == "sk_test_51Habcdefghijkl" and "sk_test" not in r.text
    assert t.event_cursor.endswith(":")

def test_restricted_key_without_account_read_falls_back(api, selfserve):
    fake.account_error = AccountUnavailable()
    r = put_key(api, "rk_test_51Habcdefghijkl", account_label="Acme sandbox")
    assert r.json()["account_id"] is None and r.json()["account_name"] == "Acme sandbox" and ("check_access", {}) in fake.calls

def test_rejected_key_returns_400_without_echo(api, selfserve, caplog):  # InvalidStripeKey → 400 "Stripe rejected this key."; key absent from body and caplog.text
def test_livemode_account_rejected(api, selfserve):                      # account livemode True → 400 test-mode message
def test_connect_requires_finance_admin(api, tenant):                    # sales@aurva.example → 403
def test_disconnect_clears_key(api, selfserve, db):                      # DELETE → GET connected False; stripe_key_enc None; POST /setup/sync-stripe → 409 (real dependency)
def test_audit_never_contains_key(api, selfserve, db):                   # no audit details_json contains "sk_test"
def test_setup_status_stripe_check_for_selfserve(api, selfserve):        # not connected → stripe check ok False, detail "Connect your Stripe test key"
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_stripe_connection.py -v` · Expected: FAIL (404).

- [ ] **Step 3: Implement gateway additions and fake.** `account_summary`/`check_access` map `stripe.AuthenticationError` → `InvalidStripeKey`, `stripe.PermissionError` → `AccountUnavailable`.

- [ ] **Step 4: Implement `connection.py` + router.** Order: strip → `"_live_" in key` → 400 test-mode copy → `re.fullmatch(r"(sk|rk)_test_[A-Za-z0-9]{10,}", key)` else 400 malformed copy → `account_summary()` (on `AccountUnavailable`: `check_access()`, `account_id=None`, `account_name=account_label or "Stripe account"`; on `InvalidStripeKey`: 400 "Stripe rejected this key."; `livemode` → 400 test-mode copy) → encrypt + store + audit + commit. `setup_status._stripe_check`: self-serve tenant without key → `{"ok": False, "detail": "Connect your Stripe test key"}`; seeded copy unchanged.

- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/app/connection.py backend/app/routers/stripe_connection.py backend/app/stripe_gateway.py backend/app/routers/setup.py backend/app/main.py backend/tests/fakes.py backend/tests/test_stripe_connection.py
git commit -m "feat: connect a company's own Stripe test key" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/connection.py backend/app/routers/stripe_connection.py backend/app/stripe_gateway.py backend/app/routers/setup.py backend/app/main.py backend/tests/fakes.py backend/tests/test_stripe_connection.py
```

---

### Task 5: Units and micros tiers (money + migration 0008)

**Track:** backend · **Depends on:** 1

**Files:**
- Create: `backend/app/units.py`, `backend/migrations/versions/0008_units_micros.py`
- Modify: `backend/app/money.py`, `backend/app/models.py` (`PricingPlan` columns), `backend/app/catalog.py` (`PLAN_SPECS` in micros; metered spec sends `unit_amount_decimal`), `backend/app/stripe_gateway.py` (`ensure_price` metered tiers read `unit_amount_decimal`), `backend/app/tenants.py` (`tenant_summary` adds unit fields), `backend/app/routers/margin.py` (`list_plans` emits micros), mechanical `Tier(x, c)` → `Tier(x, c * 10_000)` and `unit_amount_cents` → `unit_amount_micros` in `backend/tests/{conftest,test_money,test_margin,test_policy,test_catalog,test_schema,test_stripe_gateway,test_rehearse}.py`
- Test: `backend/tests/test_units.py`, additions to `backend/tests/test_money.py`

**Interfaces:**
- Produces (`money.py`): `@dataclass(frozen=True) class Tier: up_to: int | None; unit_amount_micros: int` (micros per display unit); `line_cents(units: int, unit_amount_micros: int, per: int = 1) -> int` (half up: `n = units * unit_amount_micros`, `d = per * MICROS_PER_CENT`, `(2 * n + d) // (2 * d)`); `graduated_lines_cents(quantity: int, tiers: Sequence[Tier], per: int = 1) -> list[tuple[int, int]]` (units, cents for each tier with usage); `graduated_charge_cents(quantity: int, tiers: Sequence[Tier], per: int = 1) -> int` (sum of `line_cents`; same errors as today); `stripe_unit_amount_decimal(unit_amount_micros: int, per: int) -> str` (cents per meter unit, `micros / 10_000 / per`, ≤ 12 decimals, no exponent, trailing zeros stripped); `tiers_from_json` / `tiers_to_json` use keys `up_to`, `unit_amount_micros`. `up_to` is in meter units (tokens for tokens), which equal display quantities for all four units.
- Produces (`units.py`): `UNITS = ("minutes", "tokens", "requests", "custom")`; `@dataclass(frozen=True) class UnitSpec: unit: str; per: int; singular: str; plural: str; price_suffix: str`; `unit_spec(unit: str | None, unit_label: str | None = None) -> UnitSpec` (None → minutes; custom `"page"` → `UnitSpec("custom", 1, "page", "pages", "/page")`); `billable_units(unit: str, raw_quantity: int) -> int` (minutes → `money.billable_minutes(seconds)`, others → raw); `tenant_unit(db, tenant_id: str) -> UnitSpec`; `meter_event_name(tenant: Tenant | None) -> str`.
- Produces (`PricingPlan` columns): `collection_method String(30) NOT NULL default "charge_automatically"`, `days_until_due Integer NULL`, `stripe_product_id String(100) NULL`, `version Integer NOT NULL default 1`, `previous_prices JSON NULL` (list of `{"version", "metered_price_id", "platform_price_id", "tiers", "platform_fee_cents"}`).
- Produces: `tenant_summary` adds `"per"`, `"price_suffix"`, `"singular"`, `"plural"`.

- [ ] **Step 1: Write the failing tests**

```python
STANDARD = (Tier(10_000, 120_000), Tier(50_000, 100_000), Tier(None, 90_000))
TOKENS = (Tier(1_000_000, 2_000), Tier(None, 1_500))     # $0.002 then $0.0015 per 1K tokens

@pytest.mark.parametrize("qty,cents", [(0, 0), (10_000, 120_000), (18_010, 200_100), (40_120, 421_200), (60_050, 610_450)])
def test_whole_cent_plans_byte_identical(qty, cents):
    assert graduated_charge_cents(qty, STANDARD) == cents
    assert graduated_charge_cents(40_120, (Tier(10_000, 180_000), Tier(50_000, 160_000), Tier(None, 140_000))) == 661_920

@pytest.mark.parametrize("qty,cents", [(1_234_567, 235), (1_000_001, 200), (1_030_000, 205), (2_500, 1), (3_300, 1)])
def test_token_tiers_round_half_up_per_line(qty, cents):        # spike T0 Q1 table
    assert graduated_charge_cents(qty, TOKENS, per=1000) == cents

def test_graduated_lines_cents():
    assert graduated_lines_cents(1_000_001, TOKENS, per=1000) == [(1_000_000, 200), (1, 0)]

@pytest.mark.parametrize("micros,per,text", [(2_000, 1000, "0.0002"), (1_500, 1000, "0.00015"), (120_000, 1, "12"), (125_000, 1, "12.5"), (1, 1000, "0.0000001")])
def test_stripe_unit_amount_decimal(micros, per, text):
    assert stripe_unit_amount_decimal(micros, per) == text

def test_migration_0008_converts_cent_tiers(tmp_path, monkeypatch):
    # at 0007: pricing_plans tiers_json [{"up_to": 10000, "unit_amount_cents": 12}, {"up_to": None, "unit_amount_cents": 9}] → head
    assert tiers == [{"up_to": 10000, "unit_amount_micros": 120000}, {"up_to": None, "unit_amount_micros": 90000}]
    assert (collection_method, version) == ("charge_automatically", 1)
    # downgrade to 0007 restores unit_amount_cents

def test_unit_specs():   # tokens → per 1000, "/1K tokens"; requests → "/request"; minutes → "/min"; custom "page" → "/page"
def test_billable_units():  # ("minutes", 61) → 2; ("minutes", 9) → 0; ("tokens", 40_000) → 40_000
def test_meter_event_name(db, tenant, selfserve):  # aurva → "voice_minutes"; acme-legal-x7k2 → "mp_usage_acme_legal_x7k2"
def test_catalog_sends_same_decimal_strings(db, fake_stripe):  # ensure_catalog standard metered spec tiers' unit_amount_decimal == ["12", "10", "9"]
def test_me_reports_unit_fields(api, selfserve):  # tenant per 1000, price_suffix "/1K tokens", plural "tokens"
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_money.py tests/test_units.py -v` · Expected: FAIL.

- [ ] **Step 3: Implement `money.py` and `units.py`.** `stripe_unit_amount_decimal` uses `Decimal(micros) / Decimal(10_000 * per)` formatted with `format(value.normalize(), "f")`.

- [ ] **Step 4: Write migration `0008_units_micros.py`** (`revision="0008_units_micros"`, `down_revision="0007_tenants"`): add the five `pricing_plans` columns (`batch_alter_table`), rewrite each row's `tiers_json` to micros (`× 10,000`). Downgrade converts back (raise if a tier is not divisible by 10,000) and drops the columns.

- [ ] **Step 5: Update callers and fixtures.** Catalog `PLAN_SPECS` in micros, metered spec tiers `{"up_to", "unit_amount_decimal": stripe_unit_amount_decimal(t.unit_amount_micros, 1)}`; live `ensure_price` sends `t["unit_amount_decimal"]`; `tenant_summary` unit fields; test fixtures converted (values ×10,000). `scripts/rehearse.py` needs no change (it reads tiers from `/plans` through `tiers_from_json`).

- [ ] **Step 6: Run the full suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS (unchanged expected amounts in every legacy test prove Aurva is byte-identical).

- [ ] **Step 7: Commit**

```bash
git add backend/app/money.py backend/app/units.py backend/app/models.py backend/app/catalog.py backend/app/stripe_gateway.py backend/app/tenants.py backend/app/routers/margin.py backend/migrations/versions/0008_units_micros.py backend/tests
git commit -m "feat: micros tier prices per display unit with Stripe's per-line rounding" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/money.py backend/app/units.py backend/app/models.py backend/app/catalog.py backend/app/stripe_gateway.py backend/app/tenants.py backend/app/routers/margin.py backend/migrations/versions/0008_units_micros.py backend/tests
```

---
### Task 6: Plan builder → tenant Stripe, plans API

**Track:** backend · **Depends on:** 4, 5

**Files:**
- Create: `backend/app/plans.py`, `backend/app/routers/plans.py`
- Modify: `backend/app/stripe_gateway.py` (`ensure_product`, `ensure_price` accepts `spec["product"]`, `archive_price`), `backend/tests/fakes.py`, `backend/app/routers/margin.py` (remove `list_plans`; it moves to `routers/plans.py`), `backend/app/routers/setup.py` (meter/plans checks per tenant), `backend/app/main.py` (include router), `backend/tests/conftest.py` (`growth` fixture)
- Test: `backend/tests/test_plans.py`

**Interfaces:**
- Consumes: `get_gateway` (Task 3); `Tier`, `stripe_unit_amount_decimal`, `UnitSpec`, `unit_spec`, `meter_event_name`, `PricingPlan` columns (Task 5); `require_finance_admin`.
- Produces (gateway): `ensure_product(*, product_id: str, name: str) -> str` (retrieve by id, create with that id if missing); `ensure_price(..., spec)` uses `spec["product"]` when present instead of `product_data` (Aurva path unchanged); `archive_price(price_id: str) -> None` (`active=False`). Fake: `self.products: dict[str, str]`, `self.archived: set[str]`.
- Produces (`plans.py`): `class TierIn(BaseModel): up_to_display: int | None = Field(gt=0); unit_amount_micros: int = Field(ge=0, le=10_000 * MICROS_PER_USD)`; `class CollectionIn(BaseModel): method: Literal["charge_automatically", "send_invoice"] = "charge_automatically"; days_until_due: int | None = Field(None, ge=1, le=90)` (send_invoice defaults to 30); `class PlanIn(BaseModel): name: str (1–60); platform_fee_cents: int (0–10,000,000); tiers: list[TierIn] (1–5); collection: CollectionIn = CollectionIn(); unit: Literal["minutes","tokens","requests","custom"] | None = None; unit_label: str | None (1–30, `^[a-z][a-z ]*$`)`; `plan_key_for(name: str) -> str` (`[a-z0-9_]`, max 30); `create_plan(db, gateway, *, principal: Principal, body: PlanIn) -> PricingPlan`; `update_plan(db, gateway, *, principal: Principal, plan_key: str, body: PlanIn) -> PricingPlan`; `plans_payload(db, tenant_id: str) -> dict`.
- Produces (Stripe naming, `tid = re.sub(r"[^a-z0-9_]", "_", tenant_id)`): product id `mp_{tid}_{plan_key}`; lookup keys `mp_{tid}_{plan_key}_fee_v{version}` (only when `platform_fee_cents > 0`) and `mp_{tid}_{plan_key}_usage_v{version}`; meter `ensure_meter(event_name=meter_event_name(tenant), display_name=f"MarginPulse {unit.plural}")` stored in `MarginPolicy.stripe_meter_id`; metered tiers `[{"up_to": t.up_to_display, "unit_amount_decimal": stripe_unit_amount_decimal(t.unit_amount_micros, unit.per)}]`.
- Produces (HTTP): `POST /api/v1/plans` (finance admin, self-serve only) → 201 plan item; `PUT /api/v1/plans/{plan_key}` → plan item (version + 1, new prices, old prices archived and appended to `previous_prices`); `GET /api/v1/plans` (key/session) → `{"unit", "unit_label", "per", "price_suffix", "plans": [{"plan_key", "name", "version", "platform_fee_cents", "tiers": [{"up_to", "unit_amount_micros"}], "collection": {"method", "days_until_due"}, "stripe": {"product_id", "platform_price_id", "metered_price_id"}}]}` (order: standard, premium, then by key). Audit `plan.created` / `plan.updated` `{plan_key, version, metered_price_id}`.
- Produces (tests): fixture `growth` (needs `selfserve`) — `PricingPlan(tenant_id="acme-legal-x7k2", plan_key="growth", name="Growth", platform_fee_cents=1000, tiers = 1,000,000 @ 2,000 micros then ∞ @ 1,500 micros, stripe_platform_price_id="price_growth_fee", stripe_metered_price_id="price_growth_usage", stripe_product_id="mp_acme_legal_x7k2_growth")` and `MarginPolicy.stripe_meter_id="mtr_acme"`, acme connected with `sk_test_acme`; used by Tasks 10, 13, 17, 19, 21, 23.
- Errors: first plan without `unit` → 422 "Choose a unit for your first plan."; different unit later → 409 "Your unit is already {unit}."; 4th plan → 409 "A company can have at most 3 plans."; same key → 409 "A plan named {name} already exists."; tiers not rising or not ending unlimited → 422 "Tiers must rise and end with an unlimited tier."; seeded tenant → 409 "Seeded workspaces manage plans with make stripe-bootstrap."; any Stripe error → 502 "Stripe could not save this plan." with no DB change.

- [ ] **Step 1: Write the failing tests** (`test_plans.py`; acme connected, `get_gateway` override → `fake_stripe`)

```python
GROWTH = {"name": "Growth", "platform_fee_cents": 1000, "unit": "tokens",
          "tiers": [{"up_to_display": 1000000, "unit_amount_micros": 2000}, {"up_to_display": None, "unit_amount_micros": 1500}]}

def test_create_token_plan_sends_decimal_tiers(api, selfserve, fake_stripe, db):
    assert api.post("/api/v1/plans", json=GROWTH).status_code == 201
    metered = next(kw for m, kw in fake_stripe.calls if m == "ensure_price" and kw["spec"]["type"] == "metered")
    assert metered["spec"]["tiers"] == [{"up_to": 1000000, "unit_amount_decimal": "0.0002"}, {"up_to": None, "unit_amount_decimal": "0.00015"}]
    assert metered["lookup_key"] == "mp_acme_legal_x7k2_growth_usage_v1" and metered["spec"]["product"] == "mp_acme_legal_x7k2_growth"
    assert ("ensure_meter", {"event_name": "mp_usage_acme_legal_x7k2", "display_name": "MarginPulse tokens"}) in fake_stripe.calls
    assert db.get(Tenant, selfserve.tenant_id).usage_unit == "tokens"

def test_get_plans_reports_unit_and_micros(api, selfserve):   # unit "tokens", per 1000, price_suffix "/1K tokens", tiers [{"up_to": 1000000, "unit_amount_micros": 2000}, …]
def test_aurva_plans_payload(api, tenant):                    # unit "minutes", per 1; standard tiers [{"up_to": 10000, "unit_amount_micros": 120000}, …]; collection {"method": "charge_automatically", "days_until_due": None}
def test_first_plan_requires_unit(api, selfserve):            # unit missing on a fresh tenant (usage_unit None) → 422 copy
def test_unit_cannot_change(api, selfserve):                  # second plan with unit "requests" → 409 "Your unit is already tokens."
def test_at_most_three_plans(api, selfserve):
def test_tiers_must_end_unlimited(api, selfserve):
def test_send_invoice_plan_defaults_30_days(api, selfserve):  # collection {"method": "send_invoice"} → days_until_due 30
def test_edit_creates_new_prices_and_archives_old(api, selfserve, fake_stripe):
    # PUT /plans/growth with new tiers → version 2, lookup keys …_v2, archive_price called for both v1 ids,
    # previous_prices[0] == {"version": 1, "metered_price_id": <v1>, "platform_price_id": <v1 fee>, "tiers": [...], "platform_fee_cents": 1000}
def test_stripe_failure_writes_nothing_and_retry_is_idempotent(api, selfserve, fake_stripe, db):
    # fail_next["ensure_price"] → 502 "Stripe could not save this plan.", no PricingPlan row; retry → 201, ensure_product with the same id, one metered + one fee price total
def test_seeded_tenant_cannot_use_plan_builder(api, tenant):
def test_plans_are_tenant_scoped(api, tenant, selfserve):     # aurva GET /plans has no "growth"
def test_setup_status_aurva_strings_unchanged(api, tenant):   # details "Meter voice_minutes connected", "Standard, Premium synced"
def test_setup_status_selfserve_plan_checks(api, selfserve):  # before: plans detail "Create your first plan"; after Growth: meter "Meter mp_usage_acme_legal_x7k2 connected", plans "1 plan synced"
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_plans.py -v` · Expected: FAIL.

- [ ] **Step 3: Implement gateway additions + fake.**

- [ ] **Step 4: Implement `plans.py` and the router.** All Stripe calls happen before any DB write; then plan row, policy meter id, tenant unit and audit in one commit. Setup status: seeded tenants keep today's strings; self-serve meter detail `f"Meter {event_name} connected"` / "Create your first plan to set up the meter", plans detail `f"{n} plan synced"` / `f"{n} plans synced"` / "Create your first plan".

- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/app/plans.py backend/app/routers/plans.py backend/app/stripe_gateway.py backend/app/routers/margin.py backend/app/routers/setup.py backend/app/main.py backend/tests/conftest.py backend/tests/fakes.py backend/tests/test_plans.py
git commit -m "feat: plan builder creates meter, product and prices in the company's Stripe" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/plans.py backend/app/routers/plans.py backend/app/stripe_gateway.py backend/app/routers/margin.py backend/app/routers/setup.py backend/app/main.py backend/tests/conftest.py backend/tests/fakes.py backend/tests/test_plans.py
```

---

### Task 7: Frontend unit foundation + Plans screen

**Track:** frontend · **Depends on:** 2, 4, 6

**Files:**
- Create: `frontend/src/lib/units.ts`, `frontend/src/components/TierEditor.tsx`, `frontend/src/app/dashboard/plans/page.tsx`, `frontend/src/app/dashboard/plans/_plans/PlansScreen.tsx`, `frontend/src/app/dashboard/plans/_plans/plans.css`, `frontend/src/app/dashboard/plans/__tests__/plans.test.tsx`, `frontend/src/lib/__tests__/units.test.ts`
- Modify: `frontend/src/lib/types.ts`, `frontend/src/lib/format.ts`, `frontend/src/lib/plans.ts`, `frontend/src/lib/api.ts`, `frontend/src/lib/__tests__/plans.test.ts`, `frontend/src/components/AppShell.tsx` (nav item "Plans" under Workspace, `href="/dashboard/plans"`), test fixtures whose `PlanTier` used cents

**Interfaces:**
- Consumes: `/auth/me` `tenant` (Tasks 2, 5), `/stripe/connection` (Task 4), `/plans` (Task 6), `/team` (Task 2), `/auth/register` (Task 2).
- Produces (`types.ts`): `Unit = "minutes" | "tokens" | "requests" | "custom"`; `Features = { cancel_at_source: boolean; usage_alerts: boolean; quotes: boolean }`; `TenantSummary = { id; name; source: "seeded" | "self_serve"; usage_unit: Unit | null; unit_label: string | null; per: number; price_suffix: string; singular: string; plural: string; stripe_connected: boolean; stripe_account_id: string | null; features: Features }`; `Me.tenant?: TenantSummary`; `PlanTier = { up_to: number | null; unit_amount_micros: number }`; `Collection = { method: "charge_automatically" | "send_invoice"; days_until_due: number | null }`; `Plan` adds `version`, `collection`, `stripe: { product_id: string | null; platform_price_id: string | null; metered_price_id: string | null }`; `PlanList = { unit: Unit; unit_label: string | null; per: number; price_suffix: string; plans: Plan[] }`; `PlanBody`, `StripeConnection`, `TeamMember`, `RegisterBody`.
- Produces (`units.ts`): `UnitView = { unit: Unit; per: number; suffix: string; singular: string; plural: string }`; `unitOf(me: Me | null | undefined): UnitView` (missing tenant or null unit → minutes view); `exampleCharge(quantity: number, tiers: PlanTier[], per: number): number` (cents; BigInt half-up per tier line, mirror of backend `graduated_charge_cents`); `EXAMPLE_QUANTITY: Record<Unit, number> = { minutes: 1_000, tokens: 40_000, requests: 10_000, custom: 100 }`; `exampleLine(tiers, view): string` → `"40,000 tokens → $0.08"`; `parseUsdToMicros(text: string): number | null` (≤ 6 decimals).
- Produces (`format.ts`): `usdPerUnit(micros: number, unit: Unit): string` (minutes → `usdPerMin`; others → exact dollars, at least 3 decimals, trailing zeros beyond 3 stripped: `2000 → "$0.002"`, `1500 → "$0.0015"`).
- Produces (`plans.ts`): `tierLine(tiers: PlanTier[], view?: UnitView): string` (default minutes; Aurva output unchanged).
- Produces (`api.ts`): `register(body)`, `listTeam()`, `addTeamMember(email, role)`, `getStripeConnection()`, `connectStripe(apiKey: string, accountLabel?: string)`, `disconnectStripe()`, `createPlan(body: PlanBody)`, `updatePlan(planKey: string, body: PlanBody)`; a `del` helper.
- Produces (`TierEditor`): `TierEditor({ view, tiers, onChange, disabled? })` — rows of "Up to" (blank = unlimited, last row only) and "Price per {singular or 1K tokens}" in dollars; shows `exampleLine` live.
- Produces (screen S-Plans): list (name, `tierLine`, `feeLine`, "Card" / "Invoice, net {n}", Stripe ids linking to `https://dashboard.stripe.com/{account_id}/test/prices/{id}` and `/products/{id}`, `{account_id}/` omitted when null); "New plan" and "Edit" forms (name, unit picker only when `usage_unit` is null, fee, `TierEditor`, collection radio "Charge a card" / "Send an invoice (net 30)"); edit notice exactly "Saving creates new Stripe prices. Existing customers keep their current prices until you move them with a plan change in Deal Desk."; seeded tenants see the list without create/edit buttons.

- [ ] **Step 1: Write the failing tests**

```ts
// units.test.ts
const TOKENS = [{ up_to: 1_000_000, unit_amount_micros: 2_000 }, { up_to: null, unit_amount_micros: 1_500 }];
expect(exampleCharge(40_000, [{ up_to: null, unit_amount_micros: 2_000 }], 1000)).toBe(8);
expect(exampleCharge(1_030_000, TOKENS, 1000)).toBe(205);
expect(exampleCharge(2_500, TOKENS, 1000)).toBe(1);
expect(usdPerUnit(2_000, "tokens")).toBe("$0.002");
expect(usdPerUnit(1_500, "tokens")).toBe("$0.0015");
expect(usdPerUnit(166_667, "minutes")).toBe("$0.167");
expect(parseUsdToMicros("0.002")).toBe(2_000); expect(parseUsdToMicros("0.0000001")).toBeNull();
// plans.test.ts
expect(tierLine(STANDARD_MICROS)).toBe("first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090");
expect(tierLine(TOKENS, tokensView)).toBe("first 1,000,000 tokens @ $0.002/1K tokens · after that @ $0.0015/1K tokens");
// plans.test.tsx (mockApi keyed "METHOD /path")
// new plan: name "Growth", unit tokens, one unlimited tier "0.002" → text "40,000 tokens → $0.08";
// Save → POST /api/v1/plans body {name: "Growth", unit: "tokens", tiers: [{up_to_display: null, unit_amount_micros: 2000}], collection: {method: "charge_automatically", days_until_due: null}, platform_fee_cents: 0}
// edit form shows the exact archive notice; price link href contains "/test/prices/price_"; seeded me → no "New plan" button
```

- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- units plans` · Expected: FAIL.
- [ ] **Step 3: Implement types, `units.ts`, `format.usdPerUnit`, `plans.tierLine`, api helpers; update fixtures to micros.**
- [ ] **Step 4: Implement `TierEditor`, the Plans screen and the nav item.**
- [ ] **Step 5: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: all PASS, build succeeds.
- [ ] **Step 6: Commit**

```bash
git add frontend/src/lib frontend/src/components/TierEditor.tsx frontend/src/components/AppShell.tsx frontend/src/app/dashboard/plans frontend/src/app/dashboard/__tests__
git commit -m "feat: unit-aware frontend foundation and Plans screen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/lib frontend/src/components/TierEditor.tsx frontend/src/components/AppShell.tsx frontend/src/app/dashboard/plans frontend/src/app/dashboard/__tests__
```

---

### Task 8: Usage endpoint, ledger columns, chain, SDK `record_usage`

**Track:** backend · **Depends on:** 5

**Files:**
- Create: `backend/app/usage.py`, `backend/app/routers/usage.py`, `backend/migrations/versions/0009_usage_ledger.py`
- Modify: `backend/app/models.py` (`Call` columns + `billable_units` synonym), `backend/app/chain.py` (`call_payload`), `backend/app/calls.py` (voice rows set `unit="minutes"`, `raw_quantity=duration_seconds`), `backend/app/routers/audit.py` (`KIND_PREFIXES["calls"]` += `"usage."`), `backend/app/main.py`, `sdk/python/marginpulse.py`, `sdk/python/test_marginpulse.py`, `sdk/node/marginpulse.mjs`, `sdk/node/marginpulse.d.ts`, `sdk/node/marginpulse.test.mjs`, `sdk/README.md`
- Test: `backend/tests/test_usage.py`

**Interfaces:**
- Consumes: `billable_units`, `tenant_unit` (Task 5); `append_link`, `canonical_json` (`chain.py`); `parse_usd_to_micros`.
- Produces (`Call` columns): `unit String(20) NULL`, `raw_quantity BigInteger NULL`, `costs_json JSON NULL` (component name → micros); `billable_units = synonym("billable_minutes")`.
- Produces (`chain.call_payload`): when `call.costs_json is not None`, the payload also carries `"unit"`, `"raw_quantity"` and `"costs_json"` (dict with sorted keys); voice rows (`costs_json is None`) hash exactly as today.
- Produces (`usage.py`): `MAX_EVENTS = 500`; `class UsageRecord(BaseModel)`: `event_id` (1–100), `customer` (1–100), `occurred_at` (tz-aware), `quantity: int ≥ 0` (minutes ≤ 86,400 seconds; other units ≤ 1,000,000,000), `costs: dict[str, str | int | float]` (1–10 keys matching `^[a-z0-9_]{1,32}$`), `attributes: dict` (≤ 2,048 bytes); `@dataclass UsageResult: event_id: str; status: Literal["accepted", "duplicate", "rejected"]; billable_units: int | None = None; error: str | None = None`; `ingest_usage(db, *, tenant_id: str, records: list[dict], now: datetime) -> list[UsageResult]` (rows stored in `calls`: `call_id=event_id`, `started_at=occurred_at`, `duration_seconds = quantity if minutes else 0`, `billable_minutes = billable_units(unit, quantity)`, voice cost columns 0, `cost_total_micros = sum(costs)`, sets `policy.first_call_at`).
- Produces (HTTP): `POST /api/v1/usage` (key/session) `{"events": [...]}` → `{"results": [UsageResult...]}`; > 500 → 413 "At most 500 events per request"; tenant without a unit → 409 "Choose your unit and create a plan first."; audit `usage.ingested` `{accepted, duplicate, rejected}`.
- Produces (SDKs): Python `MarginPulse.record_usage(events: list[dict]) -> list[dict]`; Node `recordUsage(events)` — same chunking (500), retries, backoff and key hygiene as `record_calls` / `recordCalls`, posting `{"events": chunk}` to `/api/v1/usage`; d.ts types `UsageEvent`, `UsageResult`.
- Error copy: `"unknown customer '{ref}'"`, `"occurred_at is in the future"` (5 min tolerance as calls), `"costs must include at least one component"`, `"event_id already recorded with different data"`.

- [ ] **Step 1: Write the failing tests** (`test_usage.py`; `selfserve` fixture, key `acme-test-key`)

```python
EV = {"event_id": "ev_1", "customer": "acme_c1", "occurred_at": "2026-12-19T10:00:00Z", "quantity": 40000,
      "costs": {"llm": "0.0300", "embedding": "0.0012"}}

def test_token_event_accepted_with_costs_in_micros(api, selfserve, db):
    r = post_usage(api, [EV])
    assert r.json()["results"] == [{"event_id": "ev_1", "status": "accepted", "billable_units": 40000, "error": None}]
    row = db.scalar(select(Call).where(Call.call_id == "ev_1"))
    assert (row.unit, row.raw_quantity, row.billable_minutes, row.cost_total_micros) == ("tokens", 40000, 40000, 31200)
    assert row.costs_json == {"embedding": 1200, "llm": 30000}

def test_minutes_unit_bills_ceil_seconds(api, selfserve, db):     # tenant unit minutes, quantity 61 → billable_units 2
def test_same_event_id_duplicate_or_rejected(api, selfserve):     # same payload → "duplicate"; changed quantity → "rejected" with the copy above
def test_rejections(api, selfserve):                              # unknown customer, future occurred_at, costs {} → exact error copy
def test_more_than_500_events_413(api, selfserve):
def test_tenant_without_unit_409(api, selfserve, db):             # usage_unit None → 409 copy
def test_usage_rows_extend_calls_chain_and_verify(api, selfserve, db):
    assert verify_chain(db, tenant_id=selfserve.tenant_id, chain="calls").ok
    assert "costs_json" in call_payload(row)

def test_voice_call_payload_unchanged(db, tenant):
    # ingest_calls one record; payload key set == the 11 legacy keys; row_hash == sha256(f"{'0'*64}|{canonical_json(legacy_dict)}")
def test_migration_0009_backfills_and_old_chain_verifies(tmp_path, monkeypatch):
    # at 0008 insert a chained voice call; upgrade head → unit "minutes", raw_quantity == duration_seconds, verify_chain ok
def test_usage_is_tenant_scoped(api, tenant, selfserve):          # aurva key posting customer "acme_c1" → "unknown customer 'acme_c1'"
```

```python
# sdk/python/test_marginpulse.py
def test_record_usage_posts_events_in_chunks_of_500():   # 1001 events → 3 POSTs to /api/v1/usage with {"events": [...]}
def test_record_usage_retries_on_503():
```
```js
// sdk/node/marginpulse.test.mjs
test("recordUsage chunks and posts to /api/v1/usage")   // 1001 events → 3 fetches to /api/v1/usage, bodies {events: [...]}
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_usage.py -v` · Expected: FAIL.
- [ ] **Step 3: Write migration `0009_usage_ledger.py`** (`revision="0009_usage_ledger"`, `down_revision="0008_units_micros"`): add the three `calls` columns; back-fill `unit="minutes"`, `raw_quantity=duration_seconds`. Downgrade drops them.
- [ ] **Step 4: Implement model, `chain.call_payload`, `usage.py`, router, voice-row columns.**
- [ ] **Step 5: Implement the SDK methods and README section** (cURL, Python, Node examples for tokens).
- [ ] **Step 6: Run to verify pass** — `cd backend && ../.venv/bin/python -m pytest -q && cd .. && .venv/bin/python -m pytest sdk/python -q && node --test sdk/node/marginpulse.test.mjs` · Expected: all PASS.
- [ ] **Step 7: Commit**

```bash
git add backend/app/usage.py backend/app/routers/usage.py backend/migrations/versions/0009_usage_ledger.py backend/app/models.py backend/app/chain.py backend/app/calls.py backend/app/routers/audit.py backend/app/main.py backend/tests/test_usage.py sdk
git commit -m "feat: usage endpoint with per-event costs, chained ledger and SDK record_usage" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/usage.py backend/app/routers/usage.py backend/migrations/versions/0009_usage_ledger.py backend/app/models.py backend/app/chain.py backend/app/calls.py backend/app/routers/audit.py backend/app/main.py backend/tests/test_usage.py sdk
```

---

### Task 9: Metering per tenant, per-tenant worker loop

**Track:** backend · **Depends on:** 3, 8

**Files:**
- Modify: `backend/app/metering.py`, `backend/app/verification.py` (`recheck_waiting` tenant filter), `backend/app/worker.py`
- Test: additions to `backend/tests/test_worker.py`, `backend/tests/test_metering.py`

**Interfaces:**
- Consumes: `gateway_for_tenant` (Task 3), `meter_event_name` (Task 5), `Tenant`.
- Produces (`metering.py`, new keyword args default to today's behaviour so legacy tests stay as they are): `resolve_clock_times(db, gateway, *, tenant_id: str | None = None)`, `claim_batches(db, *, now, limit=CLAIM_LIMIT, clock_times=None, tenant_id: str | None = None)`, `send_due_batches(db, gateway, *, event_name, now, tenant_id: str | None = None)`, `run_metering_tick(db, gateway, *, now, tenant_id: str | None = None, event_name: str | None = None)` (None → `settings.voice_meter_event_name`).
- Produces (`verification.py`): `recheck_waiting(db, gateway, *, now, tenant_id: str | None = None) -> int`. (`worker.py`): `redrive_due(db, *, now, tenant_id: str | None = None)`.
- Produces (`worker.py`): `tenant_gateways(db, resolve=gateway_for_tenant) -> list[tuple[str, StripeGateway, str]]` (tenant id, gateway, meter event name; tenants resolving to None are skipped and logged once per process by id); `tick_all(db_factory, *, now: int, recheck: bool = True, resolve=gateway_for_tenant) -> dict` (per tenant: metering, then recheck + redrive when `recheck`, each in its own `_step` so one tenant's failure never stops another; legacy outbox once); `main()` uses `tick_all`. The old `tick()` stays for its existing tests.

- [ ] **Step 1: Write the failing tests** (`test_worker.py`)

```python
def test_tick_all_sends_each_tenants_batches_with_its_own_gateway(db_engine, tenant, selfserve):
    # calls for bluefin (aurva) and acme_c1; resolve → {"aurva": P, "acme-legal-x7k2": A}
    tick_all(factory, now=NOW, resolve=lambda db, tid: gws.get(tid))
    assert {e["stripe_customer_id"] for e in P.meter_events} == {"cus_bluefin"} and {e["event_name"] for e in P.meter_events} == {"voice_minutes"}
    assert {e["stripe_customer_id"] for e in A.meter_events} == {"cus_acme1"} and {e["event_name"] for e in A.meter_events} == {"mp_usage_acme_legal_x7k2"}

def test_tick_all_skips_selfserve_without_key(db_engine, tenant, selfserve):   # acme → None: its calls keep meter_batch_id None; aurva sent
def test_one_tenant_failure_does_not_stop_others(db_engine, tenant, selfserve): # A.fail_next["send_meter_event"] → aurva batch "sent", acme batch pending attempts 1
def test_recheck_waiting_is_tenant_scoped(db, tenant, selfserve):               # waiting rows for both; recheck_waiting(…, tenant_id="acme-legal-x7k2") → get_invoice only for acme's invoice
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_worker.py -v` · Expected: FAIL (`tick_all` missing).
- [ ] **Step 3: Implement the tenant filters** (`Call.tenant_id == tenant_id` in claim/clock queries, `MeterBatch.tenant_id == tenant_id` in send, `InvoiceVerification.tenant_id` in recheck/redrive).
- [ ] **Step 4: Implement `tenant_gateways` and `tick_all`; switch `main()`.**
- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.
- [ ] **Step 6: Commit**

```bash
git add backend/app/metering.py backend/app/verification.py backend/app/worker.py backend/tests/test_worker.py backend/tests/test_metering.py
git commit -m "feat: worker meters and rechecks each tenant with its own Stripe key" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/metering.py backend/app/verification.py backend/app/worker.py backend/tests/test_worker.py backend/tests/test_metering.py
```

---

### Task 10: Margin and R1 per display unit

**Track:** backend · **Depends on:** 5, 8

**Files:**
- Modify: `backend/app/margin.py`, `backend/app/policy.py`, `backend/app/deals.py`, `backend/app/routers/margin.py`, `backend/app/routers/deals.py` (evaluate passes the unit), `mcp-server/server.py` (`get_margin` unit-aware)
- Test: additions to `backend/tests/test_margin.py`, `backend/tests/test_policy.py`, `backend/tests/test_deals.py`

**Interfaces:**
- Consumes: `UnitSpec`, `tenant_unit` (Task 5); `graduated_charge_cents(…, per)`; `Call.costs_json` (Task 8).
- Produces (`margin.py`, field names kept, meaning "per display unit"): `cost_basis(db, *, tenant_id, end_customer_id, now, policy, per: int = 1) -> CostBasis` (`micros_per_min = cost * per // units` when units ≥ `min_basis_minutes`); `customer_snapshot(db, *, ec, policy, plan, unit: UnitSpec | None = None) -> MarginSnapshot` (revenue with `per`; `price_micros_per_min = revenue * 10_000 * per // units`; `cost_micros_per_min = total * per // units`; `cost_mix_micros_per_min` = voice columns for rows without `costs_json` plus `costs_json` components by name, each `× per // units`; minutes tenants give today's numbers).
- Produces (`policy.py`): `PlanTerms.per: int = 1`; `revenue_after_cents` / `effective_price_micros` use it; `format_usd_per_unit(micros: int, unit: UnitSpec | None) -> str` (minutes → `format_usd_per_min`; else exact dollars with ≥ 3 decimals, trailing zeros stripped); `evaluate(..., unit: UnitSpec | None = None)`: minutes → today's text exactly; other units → `"{Customer}'s usage costs {C}{suffix} over the last 30 days. At your {floor}% floor the lowest price you can charge is {Pmin}{suffix}. This {change} would charge {Peff}{suffix}."` and default note `" Not enough usage history for {Customer} ({n} {plural}). Using your default cost of {C}{suffix}."`.
- Produces (HTTP): `GET /api/v1/margin/customers` and `/margin/customers/{id}` add `"unit": {"unit", "per", "price_suffix", "singular", "plural"}`; `POST /deals/evaluate` explanations unit-aware.

- [ ] **Step 1: Write the failing tests**

```python
def test_token_margin_per_1k(db, growth):
    # growth fixture (fee 1000¢, first tier 1,000,000 @ 2,000 micros, per 1000); usage 1,000,000 tokens costing 1,500,000 micros in period
    s = customer_snapshot(db, ec=ec, policy=pol, plan=plan, unit=unit_spec("tokens"))
    assert (s.revenue_cents, s.cost_micros_per_min, s.price_micros_per_min, s.margin_bps) == (1200, 1500, 12000, 8750)

def test_cost_mix_uses_costs_json_components(db, selfserve):   # {"llm": 1_000_000, "embedding": 500_000} over 1M tokens → {"llm": 1000, "embedding": 500}

def test_policy_text_tokens():
    d = evaluate(customer_name="Acme Client One", basis=CostBasis(1500, 1_000_000, "trailing_30d"),
                 plan=PlanTerms("growth", 0, (Tier(None, 2_000),), per=1000), percent_off=40, floor_bps=2500,
                 change="discount", unit=unit_spec("tokens"))
    assert not d.allowed and d.explanation == ("Acme Client One's usage costs $0.0015/1K tokens over the last 30 days. "
        "At your 25% floor the lowest price you can charge is $0.002/1K tokens. This discount would charge $0.0012/1K tokens.")

def test_margin_list_includes_unit(api, selfserve):   # body["unit"] == {"unit": "tokens", "per": 1000, "price_suffix": "/1K tokens", "singular": "token", "plural": "tokens"}
def test_aurva_margin_unit_is_minutes(api, tenant):   # body["unit"]["price_suffix"] == "/min"; existing snapshot tests unchanged
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_margin.py tests/test_policy.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement margin, policy and deals changes** (`deals._terms(row, per)`; `_decide` passes `tenant_unit`), routers and MCP `get_margin` (adds `"unit"`).
- [ ] **Step 4: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS (Aurva policy texts unchanged).
- [ ] **Step 5: Commit**

```bash
git add backend/app/margin.py backend/app/policy.py backend/app/deals.py backend/app/routers/margin.py backend/app/routers/deals.py mcp-server/server.py backend/tests/test_margin.py backend/tests/test_policy.py backend/tests/test_deals.py
git commit -m "feat: margin, cost basis and R1 per display unit" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/margin.py backend/app/policy.py backend/app/deals.py backend/app/routers/margin.py backend/app/routers/deals.py mcp-server/server.py backend/tests/test_margin.py backend/tests/test_policy.py backend/tests/test_deals.py
```

---
### Task 11: Event pull for self-serve tenants

**Track:** backend · **Depends on:** 3, 9

**Files:**
- Create: `backend/app/event_pull.py`
- Modify: `backend/app/stripe_gateway.py` (`PULLED_EVENT_TYPES`, `list_events_since`), `backend/tests/fakes.py`, `backend/app/webhooks.py` (`process_event`, `event_tenant`, tenant guard in `handle_event` / `_onboard` / `_subscription_changed`), `backend/app/main.py` (webhook route delegates to `process_event`), `backend/app/worker.py` (`tick_all` pulls), `backend/app/config.py` (`event_pull_seconds: int = 5`)
- Test: `backend/tests/test_event_pull.py`, addition to `backend/tests/test_stripe_gateway.py`

**Interfaces:**
- Consumes: `Tenant.event_cursor` (Tasks 1, 4), `tick_all` (Task 9), `BillingEvent`.
- Produces (gateway): `PULLED_EVENT_TYPES = ("invoice.created", "invoice.paid", "invoice.payment_succeeded", "invoice.payment_failed", "invoice.finalized", "checkout.session.completed", "customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted", "billing.alert.triggered")` (≤ 20); `list_events_since(*, created_gte: int, types: Sequence[str]) -> list[dict]` — `events.list({"created": {"gte": created_gte}, "types": [...], "limit": 100})`, then `starting_after=<last id>` while `has_more`, then the whole list reversed (oldest first). Fake: `self.events: list[dict]`, `add_event(id, type, created, obj) -> dict`; returns matching events sorted by `(created, insertion order)`.
- Produces (`webhooks.py`): `event_tenant(db, event: dict) -> str | None` (invoice.* and `billing.alert.triggered` → `EndCustomer` by `data.object.customer`; `customer.subscription.*` → by subscription id, then customer; `checkout.session.completed` → `metadata.tenant_id`); `handle_event(db, gateway, event, *, now, tenant_id: str | None = None) -> str`; `process_event(db, gateway, event: dict, *, now: int, tenant_id: str | None) -> str` — returns `"duplicate"` if a `BillingEvent` with that id exists; `"foreign"` when `tenant_id` is set and `event_tenant` names a different tenant (nothing recorded); otherwise `handle_event` → `BillingEvent` row + `apply_legacy_billing` → commit; exceptions propagate after rollback. Webhook route: `process_event(..., tenant_id=None)` (Aurva path unchanged in behaviour).
- Produces (`event_pull.py`): `parse_cursor(value: str | None) -> tuple[int, str | None] | None`; `format_cursor(created: int, event_id: str) -> str` (`"<created>:<id>"`); `@dataclass PullReport: processed: int = 0; skipped: int = 0; failed_event_id: str | None = None`; `pull_tenant_events(db, gateway, *, tenant_id: str, now: int) -> PullReport` — no cursor → no-op; events from `list_events_since(created_gte=cursor.created)`; for each, oldest first: `process_event(tenant_id=tenant_id)`; on success `tenant.event_cursor = format_cursor(...)` and commit; on exception rollback, log event id and type only, stop this tenant.
- Produces (`worker.tick_all`): every `settings.event_pull_seconds`, `pull_tenant_events` for each `source == "self_serve"` tenant with a gateway, each in its own `_step`.

- [ ] **Step 1: Write the failing tests** (`test_event_pull.py`)

```python
def test_pull_processes_oldest_first_and_moves_cursor(db, selfserve, fake_stripe, monkeypatch):
    # events evt_1 (created 100), evt_2 (101), evt_3 (102) for cus_acme1; cursor "99:"
    assert handled == ["evt_1", "evt_2", "evt_3"] and tenant.event_cursor == "102:evt_3"

def test_failing_event_stops_page_and_is_retried_next_tick(db, selfserve, fake_stripe, monkeypatch):
    # handle_event raises once for evt_2
    r1 = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert r1.failed_event_id == "evt_2" and tenant.event_cursor == "100:evt_1"
    assert not db.scalar(select(BillingEvent).where(BillingEvent.stripe_event_id.in_(["evt_2", "evt_3"])))
    r2 = pull_tenant_events(db, fake_stripe, tenant_id=TID, now=NOW)
    assert r2.processed == 2 and tenant.event_cursor == "102:evt_3"

def test_other_tenants_unaffected_by_failure(db_engine, selfserve, monkeypatch):  # second self-serve tenant "beta-labs-q1w2" built inline; tick_all: acme fails on evt_2, beta's events all processed and its cursor moves
def test_duplicate_event_is_skipped_and_cursor_advances(db, selfserve, fake_stripe):  # BillingEvent exists for evt_1 → handle_event not called, cursor "100:evt_1"

def test_foreign_tenant_event_is_ignored_and_not_recorded(db, tenant, selfserve, fake_stripe):
    # acme pulls invoice.created for cus_bluefin (aurva's customer)
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=TID) == "foreign"
    assert not any(m == "hold_invoice" for m, _ in fake_stripe.calls) and db.scalar(select(BillingEvent)) is None
    assert process_event(db, fake_stripe, ev, now=NOW, tenant_id=None) != "duplicate"   # the webhook path still handles it for aurva

def test_checkout_metadata_for_other_tenant_is_ignored(db, tenant, selfserve, fake_stripe):  # metadata.tenant_id "aurva" pulled by acme → "foreign", no EndCustomer
def test_pull_without_cursor_is_noop(db, selfserve, fake_stripe):                            # event_cursor None → list_events_since never called
```

```python
# test_stripe_gateway.py (stub client)
def test_list_events_since_collects_pages_then_reverses():
    # pages [[e5, e4] has_more True, [e3] has_more False] → [e3, e4, e5]; second call has starting_after "e4";
    # params created {"gte": 100}, types == list(PULLED_EVENT_TYPES), limit 100
def test_pulled_event_types_fit_stripe_limit():   # len(PULLED_EVENT_TYPES) <= 20
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_event_pull.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement the gateway method and fake.**
- [ ] **Step 4: Implement `process_event` / `event_tenant` / tenant guards; move the webhook route's dedupe + BillingEvent code into `process_event`.** Handlers keep reading only ids, `customer` and `metadata` from payloads.
- [ ] **Step 5: Implement `event_pull.py` and the worker step.**
- [ ] **Step 6: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS (existing webhook tests unchanged).
- [ ] **Step 7: Commit**

```bash
git add backend/app/event_pull.py backend/app/stripe_gateway.py backend/app/webhooks.py backend/app/main.py backend/app/worker.py backend/app/config.py backend/tests/fakes.py backend/tests/test_event_pull.py backend/tests/test_stripe_gateway.py
git commit -m "feat: pull Stripe events per self-serve tenant with a safe cursor" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/event_pull.py backend/app/stripe_gateway.py backend/app/webhooks.py backend/app/main.py backend/app/worker.py backend/app/config.py backend/tests/fakes.py backend/tests/test_event_pull.py backend/tests/test_stripe_gateway.py
```

---

### Task 12: Customers per tenant: Checkout per plan, Add customer (net-30), import

**Track:** backend · **Depends on:** 6, 11

**Files:**
- Create: `backend/app/customers.py`, `backend/app/routers/customers.py`
- Modify: `backend/app/stripe_gateway.py` (`create_subscription(..., collection: dict | None = None)`), `backend/tests/fakes.py`, `backend/app/routers/setup.py` (`CheckoutBody.plan_key`, `sync_stripe` includes previous prices), `backend/app/webhooks.py` (`_onboard` matches previous prices too), `backend/app/main.py`
- Test: `backend/tests/test_customers.py`

**Interfaces:**
- Consumes: `PricingPlan.collection_method/days_until_due/previous_prices` (Tasks 5, 6), `get_gateway` (Task 3), tenant guard in `_onboard` (Task 11).
- Produces (gateway): `create_subscription(*, customer, price_ids, metered_price_ids, metadata, collection: dict | None = None) -> SubscriptionInfo` — `{"method": "send_invoice", "days_until_due": n}` sets `collection_method="send_invoice"`, `days_until_due=n` and omits `off_session` / `default_payment_method`; None keeps today's card path.
- Produces (`customers.py`): `class AddCustomerIn(BaseModel): name (1–200); email (contains "@", ≤ 255); country (^[A-Za-z]{2}$); external_ref (1–100); plan_key; address: AddressIn | None = None (line1, city, state, postal_code); test_clock: bool = False`; `add_customer(db, gateway, *, principal: Principal, body: AddCustomerIn, now: datetime) -> EndCustomer` (address sent as `{**address, "country": CC}`; with `test_clock` a clock `marginpulse-{tenant}-{ref}` frozen at `now` is created first; audit `customer.added` `{external_ref, plan_key, stripe_customer_id}`).
- Produces (HTTP): `POST /api/v1/customers` (session) → 201 `{"id", "external_ref", "name", "plan_key", "stripe_customer_id", "stripe_subscription_id", "collection": {"method", "days_until_due"}}`; card plan → 409 "This plan charges a card. Send a Checkout link instead."; duplicate ref → 409 "A customer with this external reference already exists"; `test_clock` outside `APP_ENV=development` + `DEMO_CONSOLE=true` → 403 "Test clocks are only available with the demo console". `POST /api/v1/setup/checkout-link` body gains `plan_key: str = "standard"`; send-invoice plan → 409 "This plan bills by invoice. Use Add customer."; metadata adds `plan_key`; price ids exclude a missing fee price; seeded copy unchanged.

- [ ] **Step 1: Write the failing tests**

```python
def test_add_customer_creates_send_invoice_subscription(api, selfserve, fake_stripe, db):
    # plan "net30" (send_invoice, 30 days)
    r = api.post("/api/v1/customers", json={"name": "Acme Client Two", "email": "ap@client2.example", "country": "us",
                                             "external_ref": "client_2", "plan_key": "net30"})
    assert r.status_code == 201 and r.json()["collection"] == {"method": "send_invoice", "days_until_due": 30}
    sub = kwargs_of(fake_stripe, "create_subscription")
    assert sub["collection"] == {"method": "send_invoice", "days_until_due": 30}
    assert kwargs_of(fake_stripe, "create_customer")["address"] == {"country": "US"}

def test_add_customer_rejects_card_plan(api, selfserve):
def test_add_customer_test_clock_only_with_demo_console(api, selfserve, monkeypatch, db):  # off → 403; on → create_test_clock called, stripe_clock_id set
def test_checkout_link_uses_chosen_plan_and_tenant(api, selfserve, fake_stripe):
    # growth → price_ids [fee, usage], metered [usage], metadata {"tenant_id": "acme-legal-x7k2", "external_ref", "name", "country", "plan_key": "growth"}
def test_checkout_link_rejects_send_invoice_plan(api, selfserve):
def test_aurva_checkout_link_defaults_to_standard(api, tenant, fake_stripe):  # no plan_key → standard prices, same success/cancel URLs as today
def test_import_is_tenant_scoped(api, tenant, selfserve, fake_stripe):         # aurva's subscriptions in the fake are not imported for acme
def test_import_includes_subscriptions_on_archived_prices(api, selfserve, fake_stripe):  # sub on a previous_prices metered id → imported with that plan_key
def test_customers_require_connected_stripe(api, selfserve):                    # real dependency, no key → 409 "Connect Stripe first"
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_customers.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement the gateway change + fake (fake records `collection`).**
- [ ] **Step 4: Implement `customers.py`, router, checkout and import changes;** append `POST /api/v1/customers` and `POST /api/v1/setup/checkout-link` to `STRIPE_ROUTES` in `test_gateways.py`.
- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.
- [ ] **Step 6: Commit**

```bash
git add backend/app/customers.py backend/app/routers/customers.py backend/app/stripe_gateway.py backend/app/routers/setup.py backend/app/webhooks.py backend/app/main.py backend/tests/fakes.py backend/tests/test_customers.py backend/tests/test_gateways.py
git commit -m "feat: per-tenant Checkout, net-30 Add customer and import" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/customers.py backend/app/routers/customers.py backend/app/stripe_gateway.py backend/app/routers/setup.py backend/app/webhooks.py backend/app/main.py backend/tests/fakes.py backend/tests/test_customers.py backend/tests/test_gateways.py
```

---

### Task 13: Verification per tenant + send-invoice (G), isolation suite

**Track:** backend · **Depends on:** 9, 10, 11, 12

**Files:**
- Create: `backend/migrations/versions/0010_invoice_collection.py`, `backend/tests/test_isolation.py`
- Modify: `backend/app/models.py` (`InvoiceVerification` columns), `backend/app/stripe_gateway.py` (`InvoiceInfo` fields, `finalize_and_send`), `backend/tests/fakes.py`, `backend/app/verification.py`, `backend/app/routers/invoices.py`, `backend/app/webhooks.py` (`invoice.finalized` → no-op tag)
- Test: additions to `backend/tests/test_verification.py`

**Interfaces:**
- Consumes: `graduated_charge_cents(…, per)` (Task 5), `PricingPlan.previous_prices` (Task 6), tenant-scoped recheck (Task 9), event path (Task 11), send-invoice customers (Task 12).
- Produces (`InvoiceVerification` columns): `collection_method String(30) NOT NULL default "charge_automatically"`, `hosted_invoice_url Text NULL`, `due_date Integer NULL`; new status `"sent"`.
- Produces (gateway): `InvoiceInfo` gains `collection_method: str = "charge_automatically"`, `hosted_invoice_url: str | None = None`, `due_date: int | None = None`; `finalize_and_send(invoice_id: str) -> InvoiceInfo` (finalize a draft with `auto_advance=False`, then `invoices.send_invoice(id)` with idempotency key `mp-send-{id}`, then `get_invoice`). Fake: `finalize_and_send` → status `"open"`, `hosted_invoice_url="https://invoice.stripe.com/i/test_{id}"`, `due_date = now + days * 86400`.
- Produces (`verification.py`): `@dataclass(frozen=True) class PricedPlan: plan_key: str; tiers: tuple[Tier, ...]; per: int`; `_metered_plans(db, tenant_id) -> dict[str, PricedPlan]` (current metered prices plus every `previous_prices` entry, `per` from `tenant_unit`); row records `inv.collection_method`; `_charge`: send-invoice rows → `finalize_and_send` → status `sent` (audit `invoice.sent` with `hosted_invoice_url`, `due_date`), card rows unchanged; `_apply_paid` moves `sent → paid`; an `open` invoice on a `sent` row changes nothing; correction descriptions for non-minute units: `"Correction: {n} unverified {plural} removed (MarginPulse)"` / `"Correction: {n} unbilled {plural} added (MarginPulse)"` (minutes copy unchanged).
- Produces (HTTP): invoice items add `"collection_method"`, `"hosted_invoice_url"`, `"due_date"`; `GET /api/v1/invoices` adds top-level `"unit"` (same shape as margin).

- [ ] **Step 1: Write the failing tests**

```python
# test_verification.py — growth fixture (per 1000); one sent batch of value 1_030_000 in the period
def test_token_invoice_verified_with_half_up_tiers(db, growth, fake_stripe):
    fake_stripe.add_draft_invoice("in_t", "cus_acme1", 1_030_000, 205, P_START, P_END, price_id="price_growth_usage")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_t", now=NOW).status == "paid"

def test_token_invoice_one_cent_drift_held(db, selfserve, fake_stripe):   # Stripe amount 204 → "held", diff["delta_cents"] == -1
def test_tier_lines_are_summed_and_zero_lines_tolerated(db, selfserve, fake_stripe):
    # lines (1_000_000, 200) + (1, 0) for ledger 1_000_001 → verified
def test_send_invoice_plan_finalizes_and_sends_never_pays(db, selfserve, fake_stripe):
    # invoice collection_method "send_invoice" → "finalize_and_send" called, "finalize_and_pay" never; row.status == "sent",
    # row.hosted_invoice_url == "https://invoice.stripe.com/i/test_in_n", row.due_date set
def test_sent_invoice_paid_by_event(db, selfserve, fake_stripe):          # mark_paid → "paid"
def test_previous_price_invoice_still_verified(db, selfserve, fake_stripe):  # usage line on an archived v1 price → priced with v1 tiers → verified
def test_redrive_skips_sent_rows(db, selfserve):                          # redrive_due excludes "sent"
```

```python
# test_isolation.py — two tenants with plans, customers, usage, invoices, deals, audit
@pytest.mark.parametrize("path", ["/api/v1/plans", "/api/v1/margin/customers", "/api/v1/invoices", "/api/v1/deals",
                                  "/api/v1/audit", "/api/v1/team"])
def test_tenant_a_never_sees_tenant_b(api, tenant, selfserve, path):   # acme login: no aurva ids/names in the body
@pytest.mark.parametrize("method,path", [("GET", "/api/v1/margin/customers/{bluefin}"), ("POST", "/api/v1/invoices/{aurva_inv}/recheck"),
                                         ("POST", "/api/v1/deals/{aurva_deal}/retry")])
def test_cross_tenant_ids_answer_404(api, tenant, selfserve, method, path):
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_verification.py tests/test_isolation.py -v` · Expected: FAIL.
- [ ] **Step 3: Write migration `0010_invoice_collection.py`** (`revision="0010_invoice_collection"`, `down_revision="0009_usage_ledger"`): the three columns; downgrade drops them.
- [ ] **Step 4: Implement gateway + fake, `PricedPlan`, send path, router fields.**
- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS (Aurva verification tests unchanged).
- [ ] **Step 6: Commit**

```bash
git add backend/migrations/versions/0010_invoice_collection.py backend/app/models.py backend/app/stripe_gateway.py backend/app/verification.py backend/app/routers/invoices.py backend/app/webhooks.py backend/tests/fakes.py backend/tests/test_verification.py backend/tests/test_isolation.py
git commit -m "feat: per-tenant invoice verification with net-30 finalize and send" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/migrations/versions/0010_invoice_collection.py backend/app/models.py backend/app/stripe_gateway.py backend/app/verification.py backend/app/routers/invoices.py backend/app/webhooks.py backend/tests/fakes.py backend/tests/test_verification.py backend/tests/test_isolation.py
```

---

### Task 14: Register page, sign-in link, Team card

**Track:** frontend · **Depends on:** 2, 7

**Files:**
- Create: `frontend/src/app/register/page.tsx`, `frontend/src/app/register/__tests__/register.test.tsx`, `frontend/src/app/dashboard/setup/_setup/TeamCard.tsx`
- Modify: `frontend/src/app/dashboard/layout.tsx` (sign-in form link), `frontend/src/app/dashboard/setup/_setup/SetupScreen.tsx` (Team card), `frontend/src/app/dashboard/setup/__tests__/setup.test.tsx`

**Interfaces:**
- Consumes: `register`, `listTeam`, `addTeamMember` (Task 7).
- Produces: `/register` in the S0 split layout: heading "Create your workspace", fields "Company name", "Work email", "Password" (hint "At least 10 characters"), button "CREATE WORKSPACE"; client check shows `role="alert"` "Use at least 10 characters." before submitting; server error message shown inline; success → `router.push("/dashboard/onboarding")`. Sign-in form gains the link "New company? Create a workspace" → `/register`; `/register` links back "Already have an account? Sign in" → `/dashboard`. Team card: member list (email + role chip), finance admins see "Add teammate" (email, role select "Finance admin" / "Deal desk"); the created temporary password is shown once in a callout with **Copy** and the text "Share this temporary password now. It won't be shown again."

- [ ] **Step 1: Write the failing tests** — register: typing a 9-character password and submitting shows "Use at least 10 characters." and makes no request; a valid submit POSTs `/api/v1/auth/register` with `{company_name, email, password}` and calls `push("/dashboard/onboarding")`; a 409 reply shows "An account with this email already exists."; sign-in renders a link named "New company? Create a workspace" with `href="/register"`. Team: GET `/api/v1/team` members render; adding `ops@acme.example` shows the temporary password and the once-only sentence; a `deal_desk` user sees no "Add teammate" button.
- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- register setup` · Expected: FAIL.
- [ ] **Step 3: Implement the page, link and Team card.**
- [ ] **Step 4: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/register frontend/src/app/dashboard/layout.tsx frontend/src/app/dashboard/setup
git commit -m "feat: register page and team management" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/app/register frontend/src/app/dashboard/layout.tsx frontend/src/app/dashboard/setup
```

---

### Task 15: Onboarding wizard

**Track:** frontend · **Depends on:** 4, 6, 7, 8, 12, 14

**Files:**
- Create: `frontend/src/app/dashboard/onboarding/page.tsx`, `frontend/src/app/dashboard/onboarding/_onboarding/{OnboardingScreen.tsx,steps.ts,onboarding.css}`, `frontend/src/app/dashboard/onboarding/__tests__/onboarding.test.tsx`
- Modify: `frontend/src/app/dashboard/setup/_setup/snippets.ts` (`usageSnippets`), `frontend/src/lib/api.ts` (`addCustomer`, `createCheckoutLink` body gains `plan_key`), `frontend/src/lib/types.ts`, `frontend/src/components/AppShell.tsx` ("Get started" nav item while incomplete), `frontend/src/app/dashboard/page.tsx` (self-serve tenant with steps 1–4 incomplete → `router.replace("/dashboard/onboarding")`), `frontend/src/app/dashboard/setup/_setup/SetupScreen.tsx` (link "Open onboarding")

**Interfaces:**
- Consumes: `/stripe/connection`, `/plans`, `/customers`, `/setup/checkout-link`, `/setup/status` (`first_call`), `/auth/api-keys`, `/setup/mode`, `TierEditor`, `exampleLine`, `unitOf`.
- Produces (`steps.ts`): `onboardingState(input: { me: Me; connection: StripeConnection; plans: PlanList; customers: number; status: SetupStatus }) -> { current: 1 | 2 | 3 | 4 | 5; done: [boolean, boolean, boolean, boolean, boolean]; complete: boolean }` — 1 connected, 2 ≥ 1 plan, 3 ≥ 1 customer, 4 `first_call.ok`, 5 `mode === "enforce"`; `complete` = steps 1–4 done.
- Produces (`snippets.ts`): `usageSnippets({ view: UnitView; customerRef: string; occurredAt: string; apiKey?: string }): Snippet[]` — cURL `POST /api/v1/usage`, Python `mp.record_usage([...])`, Node `await mp.recordUsage([...])`; quantity example per unit (tokens 40000, minutes 61 with comment "seconds", requests 1, custom 1); one cost component `"llm": "0.0300"`; `occurredAt` = `new Date().toISOString()` at render.
- Produces (screen): step 1 "Connect Stripe" (key field, optional account label, `STRIPE_PERMISSIONS` hint: write — Customers, Products, Prices, Subscriptions, Invoices, Invoice items, Checkout Sessions, Billing meters, meter events, meter event adjustments, billing alerts, Billing Portal, Quotes, Coupons, Subscription Schedules, Test clocks; read — Events; Account (optional)), success line "Connected to {account_name}"; step 2 "Unit and first plan" (unit picker, `TierEditor` with live example, fee, collection); step 3 "First customer" ("Create Checkout link" for card plans, "Add customer" form for net-30 plans); step 4 "Send first usage" (`CodeTabs` with `usageSnippets`, "Create API key" if none; check turns green "First usage received" when `first_call.ok`, polled every 3 s); step 5 "Go live" (Shadow/Enforce `SegmentedControl` with the existing explanation, "Finish" → `/dashboard`).

- [ ] **Step 1: Write the failing tests** — not connected → step 1 active; submitting `sk_live_x` shows the server message "MarginPulse only accepts test-mode keys."; after a successful PUT the text "Connected to Acme Legal" appears and step 2 opens; choosing tokens and price "0.002" shows "40,000 tokens → $0.08" and Save POSTs `/api/v1/plans` with `unit: "tokens"`; with a net-30 plan, step 3 shows the "Add customer" form and POSTs `/api/v1/customers` with `plan_key`; step 4 Python tab contains `mp.record_usage(`, `"customer": "acme_c1"` and `"quantity": 40000`; status `first_call.ok=true` → "First usage received"; `onboardingState` unit cases for each step.
- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- onboarding` · Expected: FAIL.
- [ ] **Step 3: Implement `steps.ts`, `usageSnippets`, api additions.**
- [ ] **Step 4: Implement the screen, redirect and nav item.**
- [ ] **Step 5: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: PASS.
- [ ] **Step 6: Commit**

```bash
git add frontend/src/app/dashboard/onboarding frontend/src/app/dashboard/setup frontend/src/app/dashboard/page.tsx frontend/src/lib frontend/src/components/AppShell.tsx
git commit -m "feat: five-step onboarding wizard for self-serve companies" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/app/dashboard/onboarding frontend/src/app/dashboard/setup frontend/src/app/dashboard/page.tsx frontend/src/lib frontend/src/components/AppShell.tsx
```

---

### Task 16: Unit labels everywhere, Sent / due, seeded-only Demo console

**Track:** frontend · **Depends on:** 7, 10, 13, 15

**Files:**
- Modify: `frontend/src/app/dashboard/_pulse/{overview.tsx,detail.tsx,model.ts}`, `frontend/src/components/{MathCard,CostMixBar,StatusPill,DemoConsole,AppShell}.tsx`, `frontend/src/app/dashboard/deals/_desk/{DealDesk.tsx,parts.tsx,model.ts}`, `frontend/src/app/dashboard/invoices/_inv/{InvoiceDrawer.tsx,InvoicesScreen.tsx,model.ts}`, `frontend/src/app/dashboard/setup/_setup/SetupScreen.tsx` (self-serve uses `usageSnippets`), `frontend/src/lib/types.ts` (`MarginList.unit`, `InvoiceList.unit`, `Invoice` new fields, `InvoiceStatus` `"sent"`), their tests and fixtures

**Interfaces:**
- Consumes: margin/invoice `unit` objects (Tasks 10, 13), `usdPerUnit`, `unitOf`, `usageSnippets` (Task 15).
- Produces: every per-unit price renders `usdPerUnit(micros, unit) + price_suffix`; quantities render with the unit plural ("1,030,000 tokens"); `CostMixBar({ mix })` accepts any component names (legend joined with " · ", colours `--series-1..4` by index, rest grouped as "Other"); Deal Desk hides "Change plan" when fewer than two plans and shows "Add a second plan to offer plan changes."; invoice held sentences for non-minute units: "Stripe has {n} more {plural} than your usage ledger. No usage record backs them." / "Your usage ledger has {n} {plural} Stripe didn't bill. They may still be on their way." (minutes copy unchanged); `StatusPill` `sent` → label "Sent" with an icon; drawer for `sent` shows "Sent · due {day(due_date)}" and a link "Hosted invoice ↗" to `hosted_invoice_url`; the Demo button and `DemoConsole` render only for `tenant.source === "seeded"`.

- [ ] **Step 1: Write the failing tests** — pulse with a tokens list shows "$0.012/1K tokens" and "1,000,000 tokens"; Aurva fixtures still show "$0.125/min" (existing assertions); `CostMixBar` with `{llm, embedding}` has legend "llm · embedding"; Deal Desk with one plan has no "Change plan" option and shows the sentence; invoice drawer for a `sent` row shows "Sent · due" and the hosted link; held tokens row shows the tokens sentence; self-serve `me` → no "Demo" button.
- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- pulse deals invoices shell` · Expected: FAIL.
- [ ] **Step 3: Implement the label and status changes.**
- [ ] **Step 4: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/dashboard frontend/src/components frontend/src/lib
git commit -m "feat: unit-aware labels across Margin Pulse, Deal Desk and Invoices" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/app/dashboard frontend/src/components frontend/src/lib
```

---
### Task 17: (A) Verified footer + (B) Customer Portal — backend

**Track:** backend · **Depends on:** 12, 13

**Files:**
- Create: `backend/migrations/versions/0011_invoice_footer.py`
- Modify: `backend/app/stripe_gateway.py` (`set_invoice_footer`, `ensure_portal_configuration`, `create_portal_session`), `backend/tests/fakes.py`, `backend/app/models.py` (`InvoiceVerification.footer_text Text NULL`), `backend/app/verification.py`, `backend/app/routers/invoices.py`, `backend/app/customers.py`, `backend/app/routers/customers.py`
- Test: additions to `backend/tests/test_verification.py`, `backend/tests/test_customers.py`

**Interfaces:**
- Consumes: `_charge` paths (Task 13), `ChainHead` (`chain="calls"`), customers router (Task 12).
- Produces (gateway): `set_invoice_footer(invoice_id: str, *, footer: str, custom_fields: list[dict]) -> None` (`invoices.update`); `ensure_portal_configuration() -> str` (list configurations first; if none, create with `features.invoice_history.enabled` and `features.payment_method_update.enabled` — spike T0 Q5); `create_portal_session(*, customer: str, return_url: str) -> str`. Fake: records calls; `self.portal_configs: list[str]`; session URL `https://billing.stripe.com/p/session/test_{n}`.
- Produces (`verification.py`): `footer_text(db, row: InvoiceVerification, *, released_by: str | None = None, reason: str | None = None) -> str` — verified/corrected: `f"Verified against the usage ledger by MarginPulse · ledger #{head[:8]} · {n} events"` (`head` = the tenant's calls `ChainHead.last_hash`, `n` = count of `Call` rows in the period's sent batches for that customer); released: `f"Released by {actor}: {reason}"`. `_charge` calls `set_invoice_footer` before finalize: verified rows with `custom_fields=[{"name": "Usage verified", "value": "MarginPulse"}]`, released rows with the release text and `custom_fields=[]`; stores `row.footer_text`; a footer failure is audited `invoice.footer_failed` and the charge continues. Shadow mode never writes it.
- Produces (HTTP): invoice items add `"footer_text"` (written) and `"footer_preview"` (what would be written for `held`/`waiting` rows); `POST /api/v1/customers/{id}/portal` (session) → `{"url"}` with `return_url=f"{dashboard_origin}/dashboard/customers/{id}"`; other tenant's id → 404; audit `customer.portal_link_created`.

- [ ] **Step 1: Write the failing tests**

```python
def test_verified_invoice_gets_footer_before_finalize(db, tenant, fake_stripe):
    names = [m for m, _ in fake_stripe.calls]
    assert names.index("set_invoice_footer") < names.index("finalize_and_pay")
    kw = kwargs_of(fake_stripe, "set_invoice_footer")
    assert kw["footer"] == f"Verified against the usage ledger by MarginPulse · ledger #{head[:8]} · 10 events"
    assert kw["custom_fields"] == [{"name": "Usage verified", "value": "MarginPulse"}]

def test_released_invoice_footer_names_actor_and_reason(db, tenant, fake_stripe, finance_principal):
    # footer == "Released by finance@aurva.example: Customer confirmed the extra minutes", custom_fields == []
def test_footer_failure_does_not_block_charge(db, tenant, fake_stripe):   # fail_next["set_invoice_footer"] → row "paid", audit "invoice.footer_failed"
def test_shadow_mode_never_sets_footer(db, tenant, fake_stripe):
def test_send_invoice_footer_before_send(db, selfserve, fake_stripe):     # order set_invoice_footer → finalize_and_send
def test_invoice_list_footer_fields(api, tenant):                         # verified row footer_text set; held row footer_preview starts "Verified against the usage ledger"
def test_portal_creates_configuration_once(api, selfserve, fake_stripe):  # two POSTs → urls "https://billing.stripe.com/p/session/test_1" / "_2", len(portal_configs) == 1
def test_portal_is_tenant_scoped(api, tenant, selfserve):                 # acme POST portal for bluefin's id → 404
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_verification.py tests/test_customers.py -v` · Expected: FAIL.
- [ ] **Step 3: Write migration `0011_invoice_footer.py`** (`revision="0011_invoice_footer"`, `down_revision="0010_invoice_collection"`): `invoice_verifications.footer_text`.
- [ ] **Step 4: Implement gateway + fake, `footer_text`, `_charge` hook, invoice fields, portal route.** Append `POST /api/v1/customers/{id}/portal` to `STRIPE_ROUTES`.
- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.
- [ ] **Step 6: Commit**

```bash
git add backend/migrations/versions/0011_invoice_footer.py backend/app/stripe_gateway.py backend/app/models.py backend/app/verification.py backend/app/routers/invoices.py backend/app/customers.py backend/app/routers/customers.py backend/tests/fakes.py backend/tests/test_verification.py backend/tests/test_customers.py backend/tests/test_gateways.py
git commit -m "feat: verified invoice footer and customer portal links" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/migrations/versions/0011_invoice_footer.py backend/app/stripe_gateway.py backend/app/models.py backend/app/verification.py backend/app/routers/invoices.py backend/app/customers.py backend/app/routers/customers.py backend/tests/fakes.py backend/tests/test_verification.py backend/tests/test_customers.py backend/tests/test_gateways.py
```

---

### Task 18: (A) + (B) UI

**Track:** frontend · **Depends on:** 16, 17

**Files:**
- Modify: `frontend/src/app/dashboard/invoices/_inv/InvoiceDrawer.tsx`, `frontend/src/app/dashboard/_pulse/{overview.tsx,detail.tsx}`, `frontend/src/lib/{api,types}.ts`, `frontend/src/app/dashboard/invoices/__tests__/invoices.test.tsx`, `frontend/src/app/dashboard/__tests__/customer.test.tsx`

**Interfaces:**
- Consumes: `footer_text`, `footer_preview` (Task 17), `POST /customers/{id}/portal`.
- Produces: `createPortalLink(endCustomerId: string): Promise<{ url: string }>`; drawer section "Invoice footer" showing `footer_text` under "Written to the invoice" or `footer_preview` under "Will be written when it charges"; customer row action and customer detail button "Portal link ↗" that opens the returned URL in a new tab (`window.open(url, "_blank", "noopener")`), error toast "Couldn't open the portal" on failure.

- [ ] **Step 1: Write the failing tests** — drawer for a `paid` row with `footer_text` shows "Written to the invoice" and the text; a `held` row shows "Will be written when it charges"; clicking "Portal link ↗" POSTs `/api/v1/customers/{id}/portal` and calls `window.open` with the URL.
- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- invoices customer` · Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/dashboard/invoices frontend/src/app/dashboard/_pulse frontend/src/app/dashboard/__tests__ frontend/src/lib
git commit -m "feat: show the verified footer and portal links" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/app/dashboard/invoices frontend/src/app/dashboard/_pulse frontend/src/app/dashboard/__tests__ frontend/src/lib
```

---

### Task 19: (C) Cancel at source — backend

**CUT ORDER: 3** (cut after F and D). If cut: `FEATURE_CANCEL_AT_SOURCE=false`; routes 404; Task 20 UI hidden; surpluses keep today's invoice-time correction.

**Track:** backend · **Depends on:** 9, 13

**Files:**
- Create: `backend/app/reconcile.py`
- Modify: `backend/app/stripe_gateway.py` (`cancel_meter_event`), `backend/tests/fakes.py`, `backend/app/routers/usage.py` (two routes), `backend/app/demo.py` (`stripe_sync` rows gain `cancellable`, `cancel_allowed`; `ok` subtracts cancelled units), `backend/app/config.py` (`feature_cancel_at_source: bool = True`)
- Test: `backend/tests/test_reconcile.py`, addition to `backend/tests/test_demo.py`

**Interfaces:**
- Consumes: `require_feature` (Task 2), per-tenant meter event name (`meter_event_name`), `tenant_unit`, audit rows `demo.injected_duplicate` (details `identifier`, `minutes`, `timestamp`).
- Produces (gateway): `cancel_meter_event(*, event_name: str, identifier: str) -> None` (`billing.meter_event_adjustments.create({"event_name", "type": "cancel", "cancel": {"identifier"}})`). Fake: `self.adjustments: list[dict]`; cancelled identifiers drop out of `meter_event_total`.
- Produces (`reconcile.py`): `@dataclass KnownIdentifier: identifier: str; units: int; timestamp: int; recorded_at: datetime`; `known_identifiers(db, *, tenant_id: str, end_customer_id: str) -> list[KnownIdentifier]` (audit rows whose details carry `identifier` and units, minus those already audited `usage.cancelled_at_source`); `reconcile(db, gateway, *, tenant_id: str, now: int) -> list[dict]` rows `{"end_customer_id", "external_ref", "name", "ledger_units", "stripe_units", "pending_units", "surplus_units", "cancellable": [{"identifier", "units"}], "cancel_allowed": bool, "reason": str | None}`; `cancel_at_source(db, gateway, *, principal: Principal, end_customer_id: str, identifiers: list[str], now: int) -> list[str]`. Allowed only while the customer's clock time < `ec.period_end` (spike T0 Q2) and the identifier was recorded < 24 h ago (wall time); audit `usage.cancelled_at_source` `{identifier, units}` per identifier.
- Produces (HTTP, finance admin, `require_feature("cancel_at_source")`): `GET /api/v1/usage/reconcile` → `{"customers": [...], "note": "Stripe takes about 90 seconds to reflect a cancellation."}`; `POST /api/v1/usage/cancel-at-source` `{end_customer_id, identifiers}` → `{"cancelled": [...]}`. Errors: unknown identifier → 409 "Only identifiers MarginPulse recorded can be cancelled."; closed period → 409 "The period has closed. Use an invoice correction instead."; older than 24 h → 409 "Stripe only cancels usage within 24 hours. Use an invoice correction instead."

- [ ] **Step 1: Write the failing tests**

```python
def test_reconcile_lists_injected_identifier_as_cancellable(api, tenant, fake_stripe, db):   # after demo inject 20 → surplus_units 20, cancellable [{"identifier": "mp-inject-…", "units": 20}], cancel_allowed True
def test_cancel_sends_adjustment_and_audits(api, tenant, fake_stripe, db):
    assert fake_stripe.adjustments == [{"event_name": "voice_minutes", "identifier": ident}]
    # audit usage.cancelled_at_source {"identifier": ident, "units": 20}; reconcile now shows surplus_units 0
def test_cancel_refused_after_period_close(api, tenant, fake_stripe):   # fake.now >= period_end → 409 copy
def test_cancel_refused_after_24_hours(api, tenant, fake_stripe):
def test_unknown_identifier_refused(api, tenant):
def test_selfserve_uses_its_meter_event_name(api, selfserve, fake_stripe):   # adjustment event_name "mp_usage_acme_legal_x7k2"
def test_feature_flag_off_returns_404(api, tenant, monkeypatch):
def test_cancel_is_tenant_scoped(api, tenant, selfserve):                    # acme cancelling for bluefin → 404
def test_demo_stripe_sync_rows_offer_cancel(api, tenant, fake_stripe):       # test_demo.py: row has "cancellable" and "cancel_allowed"
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_reconcile.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement gateway + fake, `reconcile.py`, routes, demo row fields.** Append `GET /api/v1/usage/reconcile` and `POST /api/v1/usage/cancel-at-source` to `STRIPE_ROUTES`.
- [ ] **Step 4: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.
- [ ] **Step 5: Commit**

```bash
git add backend/app/reconcile.py backend/app/stripe_gateway.py backend/app/routers/usage.py backend/app/demo.py backend/app/config.py backend/tests/fakes.py backend/tests/test_reconcile.py backend/tests/test_demo.py backend/tests/test_gateways.py
git commit -m "feat: cancel surplus meter events at the source" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/reconcile.py backend/app/stripe_gateway.py backend/app/routers/usage.py backend/app/demo.py backend/app/config.py backend/tests/fakes.py backend/tests/test_reconcile.py backend/tests/test_demo.py backend/tests/test_gateways.py
```

---

### Task 20: (C) Cancel at source — UI

**CUT ORDER: 3.** If cut: nothing renders because `features.cancel_at_source` is false.

**Track:** frontend · **Depends on:** 16, 19

**Files:**
- Create: `frontend/src/app/dashboard/setup/_setup/ReconcileCard.tsx`
- Modify: `frontend/src/components/DemoConsole.tsx` (Check Stripe step), `frontend/src/app/dashboard/setup/_setup/SetupScreen.tsx`, `frontend/src/lib/{api,types}.ts`, `frontend/src/app/dashboard/setup/__tests__/setup.test.tsx`

**Interfaces:**
- Consumes: `GET /usage/reconcile`, `POST /usage/cancel-at-source`, demo stripe-sync `cancellable` / `cancel_allowed`.
- Produces: `getReconcile()`, `cancelAtSource(endCustomerId: string, identifiers: string[])`; button "Cancel at source" on rows with `cancellable.length > 0 && cancel_allowed` (Demo console Check Stripe step for seeded tenants; "Usage reconciliation" card on Setup for self-serve tenants), disabled with the row's `reason` as tooltip otherwise; after success, toast "Cancelled at Stripe" with body = the API `note`; everything hidden when `me.tenant.features.cancel_at_source` is false.

- [ ] **Step 1: Write the failing tests** — Demo console row with a cancellable identifier shows "Cancel at source"; clicking POSTs `{end_customer_id, identifiers: ["mp-inject-1"]}` and shows the toast with "about 90 seconds"; `cancel_allowed=false` → button disabled; flag off → no button and no card.
- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- setup` · Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/dashboard/setup frontend/src/components/DemoConsole.tsx frontend/src/lib
git commit -m "feat: cancel-at-source controls in the demo console and setup" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/app/dashboard/setup frontend/src/components/DemoConsole.tsx frontend/src/lib
```

---

### Task 21: (D) Usage alerts — backend

**CUT ORDER: 2** (cut after F). If cut: `FEATURE_USAGE_ALERTS=false`; routes 404; `billing.alert.triggered` is recorded but not surfaced; Task 22 UI hidden.

**Track:** backend · **Depends on:** 6, 11

**Files:**
- Create: `backend/app/alerts.py`, `backend/migrations/versions/0012_usage_alerts.py`
- Modify: `backend/app/models.py` (`EndCustomer.stripe_alert_id String(100) NULL`, `EndCustomer.alert_threshold_units BigInteger NULL`), `backend/app/stripe_gateway.py` (`create_usage_alert`, `archive_alert`), `backend/tests/fakes.py`, `backend/app/routers/customers.py`, `backend/app/webhooks.py` (`billing.alert.triggered`), `backend/app/routers/margin.py` (`alerts` list), `backend/app/config.py` (`feature_usage_alerts: bool = True`), `Makefile` (`WEBHOOK_EVENTS` += `billing.alert.triggered`)
- Test: `backend/tests/test_alerts.py`

**Interfaces:**
- Consumes: `MarginPolicy.stripe_meter_id`, `tenant_unit`, `process_event`/`event_tenant` (Task 11), `require_feature` (Task 2).
- Produces (gateway, spike T0 Q3 shape): `create_usage_alert(*, title: str, meter_id: str, stripe_customer_id: str, threshold: int) -> str` (`billing.alerts.create({"title", "alert_type": "usage_threshold", "usage_threshold": {"gte": threshold, "meter": meter_id, "recurrence": "one_time", "filters": [{"type": "customer", "customer": stripe_customer_id}]}})`); `archive_alert(alert_id: str) -> None`.
- Produces (`alerts.py`): `set_alert(db, gateway, *, principal: Principal, end_customer_id: str, threshold_units: int | None) -> EndCustomer` (archives an existing alert first; None clears; audit `usage.alert_set` `{threshold_units, stripe_alert_id}` / `usage.alert_removed`); `on_alert_triggered(db, event: dict) -> str` (reads `data.object.customer`, `.value`, `.alert.id`, `.created`; audit `usage.alert_triggered` `{threshold_units, value, alert_id, triggered_at}` on the end customer; unknown customer → `"ignored"`); `active_alerts(db, tenant_id: str, unit: UnitSpec) -> list[dict]` = triggers with `triggered_at ≥ ec.period_start`, each `{"end_customer_id", "name", "threshold_units", "value", "triggered_at", "message"}` with `message = f"{name} passed {threshold:,} {unit.plural} this period"`.
- Produces (HTTP): `PUT /api/v1/customers/{id}/alert` (finance admin) `{"threshold_units": int > 0 | null}` → `{"end_customer_id", "threshold_units", "stripe_alert_id"}`; `GET /api/v1/margin/customers` adds `"alerts": [...]` (empty when the flag is off).

- [ ] **Step 1: Write the failing tests**

```python
def test_set_alert_creates_stripe_alert(api, selfserve, fake_stripe, db):
    r = api.put(f"/api/v1/customers/{ec_id}/alert", json={"threshold_units": 5_000_000})
    kw = kwargs_of(fake_stripe, "create_usage_alert")
    assert (kw["threshold"], kw["meter_id"], kw["stripe_customer_id"]) == (5_000_000, "mtr_acme", "cus_acme1")
    assert db.get(EndCustomer, ec_id).alert_threshold_units == 5_000_000

def test_null_threshold_archives_alert(api, selfserve, fake_stripe):
def test_replacing_alert_archives_previous(api, selfserve, fake_stripe):
def test_triggered_event_surfaces_banner(api, selfserve, fake_stripe, db):
    # pulled billing.alert.triggered {customer: "cus_acme1", value: 5_000_120, alert: {id: "alrt_1"}, created: NOW}
    assert api.get("/api/v1/margin/customers").json()["alerts"][0]["message"] == "Acme Client One passed 5,000,000 tokens this period"
def test_trigger_for_unknown_customer_ignored(db, selfserve, fake_stripe):
def test_trigger_from_previous_period_not_shown(api, selfserve, db):
def test_alert_requires_finance_admin_and_flag(api, selfserve, tenant, monkeypatch):   # deal_desk → 403; flag off → 404
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_alerts.py -v` · Expected: FAIL.
- [ ] **Step 3: Write migration `0012_usage_alerts.py`** (`revision="0012_usage_alerts"`, `down_revision="0011_invoice_footer"`): the two `end_customers` columns.
- [ ] **Step 4: Implement gateway + fake, `alerts.py`, route, event dispatch, margin `alerts`, Makefile event list.** Append the alert route to `STRIPE_ROUTES`.
- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.
- [ ] **Step 6: Commit**

```bash
git add backend/app/alerts.py backend/migrations/versions/0012_usage_alerts.py backend/app/models.py backend/app/stripe_gateway.py backend/app/routers/customers.py backend/app/webhooks.py backend/app/routers/margin.py backend/app/config.py backend/tests/fakes.py backend/tests/test_alerts.py backend/tests/test_gateways.py Makefile
git commit -m "feat: Stripe usage alerts per customer" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/alerts.py backend/migrations/versions/0012_usage_alerts.py backend/app/models.py backend/app/stripe_gateway.py backend/app/routers/customers.py backend/app/webhooks.py backend/app/routers/margin.py backend/app/config.py backend/tests/fakes.py backend/tests/test_alerts.py backend/tests/test_gateways.py Makefile
```

---

### Task 22: (D) Usage alerts — UI

**CUT ORDER: 2.** If cut: hidden by `features.usage_alerts`.

**Track:** frontend · **Depends on:** 16, 21

**Files:**
- Modify: `frontend/src/app/dashboard/_pulse/{overview.tsx,detail.tsx}`, `frontend/src/lib/{api,types}.ts`, `frontend/src/app/dashboard/__tests__/{pulse,customer}.test.tsx`

**Interfaces:**
- Consumes: `PUT /customers/{id}/alert`, `MarginList.alerts`.
- Produces: `setUsageAlert(endCustomerId: string, thresholdUnits: number | null)`; customer action "Set usage alert" (finance admins) opening a dialog: "Alert me when {name} passes" + number input in the unit plural + hint "Stripe checks usage about once a minute." + **Save alert** / **Remove alert**; Margin Pulse banner per alert showing `message` with a dismiss button; dismissed alert keys (`{end_customer_id}:{triggered_at}`) kept in `localStorage` key `mp.alerts.dismissed` (wrapped in try/catch).

- [ ] **Step 1: Write the failing tests** — list with one alert shows "Acme Client One passed 5,000,000 tokens this period"; dismiss hides it and survives re-render; dialog Save PUTs `{threshold_units: 5000000}`; Remove PUTs `{threshold_units: null}`; flag off → no action, no banner.
- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- pulse customer` · Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/dashboard/_pulse frontend/src/app/dashboard/__tests__ frontend/src/lib
git commit -m "feat: usage alert dialog and Margin Pulse banner" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/app/dashboard/_pulse frontend/src/app/dashboard/__tests__ frontend/src/lib
```

---

### Task 23: (F) Quotes — backend

**CUT ORDER: 1** (first to cut). If cut: `FEATURE_QUOTES=false`; routes 404; `deal_item` omits quote fields; Task 24 UI hidden.

**Track:** backend · **Depends on:** 3, 6

**Files:**
- Create: `backend/app/quotes.py`, `backend/migrations/versions/0013_deal_quotes.py`
- Modify: `backend/app/models.py` (`DealRequest.stripe_quote_id String(100) NULL`), `backend/app/stripe_gateway.py` (`create_quote`, `quote_pdf`), `backend/tests/fakes.py`, `backend/app/routers/deals.py`, `backend/app/deals.py` (`deal_item` quote fields), `backend/app/config.py` (`feature_quotes: bool = True`)
- Test: `backend/tests/test_quotes.py`

**Interfaces:**
- Consumes: applied deals (`status in ("applied", "overridden")`), plan prices (Task 6), `require_feature` (Task 2).
- Produces (gateway, spike T0 Q4): `create_quote(*, customer: str, price_ids: list[str], metered_price_ids: list[str], coupon_id: str | None, description: str, idempotency_key: str) -> str` (create with `line_items` [fee qty 1, metered without quantity], `discounts=[{"coupon"}]` when given, then `finalize_quote`; returns id); `quote_pdf(quote_id: str) -> bytes` (`quotes.pdf(id).io.read()`, one retry on `stripe.APIError`). Fake: `self.quotes: dict[str, dict]`, `quote_pdf` → `b"%PDF-1.4 fake"`.
- Produces (`quotes.py`): `create_deal_quote(db, gateway, *, principal: Principal, deal_id: str) -> DealRequest` (discount → customer's current plan prices + the deal's coupon `stripe_object_id`; reprice → the new plan's prices, no coupon; `description` = "Usage tiers: " + plain tier line in the tenant unit; idempotent: an existing `stripe_quote_id` is returned without a new Stripe call; audit `deal.quote_created` `{stripe_quote_id}`); `deal_quote_pdf(db, gateway, *, principal: Principal, deal_id: str) -> bytes`.
- Produces (HTTP, `require_feature("quotes")`): `POST /api/v1/deals/{id}/quote` (session) → deal item; `GET /api/v1/deals/{id}/quote/pdf` (session) → `application/pdf`, `Content-Disposition: inline; filename="quote-{id}.pdf"`; deal items add `"stripe_quote_id"` and `"quote_pdf_url": f"/api/v1/deals/{id}/quote/pdf"` (null without a quote). Not applied → 409 "Only applied changes can be quoted."

- [ ] **Step 1: Write the failing tests**

```python
def test_discount_quote_has_plan_prices_and_coupon(api, selfserve, fake_stripe):
    q = fake_stripe.quotes[deal["stripe_quote_id"]]
    assert q["price_ids"] == ["price_growth_fee"] and q["metered_price_ids"] == ["price_growth_usage"] and q["coupon_id"] == "coupon_1"
def test_reprice_quote_uses_new_plan_prices(api, selfserve, fake_stripe):
def test_blocked_deal_cannot_be_quoted(api, selfserve):          # 409 copy
def test_quote_is_idempotent(api, selfserve, fake_stripe):       # second POST → same id, one create_quote call
def test_quote_pdf_streams_bytes(api, selfserve):                # GET → 200, content starts b"%PDF-", content-type application/pdf
def test_quote_is_tenant_scoped_and_flagged(api, tenant, selfserve, monkeypatch):   # other tenant's deal → 404; flag off → 404
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_quotes.py -v` · Expected: FAIL.
- [ ] **Step 3: Write migration `0013_deal_quotes.py`** (`revision="0013_deal_quotes"`, `down_revision="0012_usage_alerts"`; if D was cut, point it at `0011_invoice_footer`).
- [ ] **Step 4: Implement gateway + fake, `quotes.py`, routes, `deal_item` fields.** Append both quote routes to `STRIPE_ROUTES`.
- [ ] **Step 5: Run to verify pass + legacy suite** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.
- [ ] **Step 6: Commit**

```bash
git add backend/app/quotes.py backend/migrations/versions/0013_deal_quotes.py backend/app/models.py backend/app/stripe_gateway.py backend/app/routers/deals.py backend/app/deals.py backend/app/config.py backend/tests/fakes.py backend/tests/test_quotes.py backend/tests/test_gateways.py
git commit -m "feat: Stripe quotes for applied deals" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/app/quotes.py backend/migrations/versions/0013_deal_quotes.py backend/app/models.py backend/app/stripe_gateway.py backend/app/routers/deals.py backend/app/deals.py backend/app/config.py backend/tests/fakes.py backend/tests/test_quotes.py backend/tests/test_gateways.py
```

---

### Task 24: (F) Quotes — UI

**CUT ORDER: 1.** If cut: hidden by `features.quotes`.

**Track:** frontend · **Depends on:** 16, 23

**Files:**
- Modify: `frontend/src/app/dashboard/deals/_desk/{DealDesk.tsx,parts.tsx}`, `frontend/src/lib/{api,types}.ts`, `frontend/src/app/dashboard/deals/__tests__/deals.test.tsx`

**Interfaces:**
- Consumes: `POST /deals/{id}/quote`, `Deal.stripe_quote_id`, `Deal.quote_pdf_url`.
- Produces: `createQuote(dealId: string): Promise<Deal>`; history rows with status `applied` or `overridden` and no quote show **Create quote**; with a quote they show the link "Quote PDF ↗" (`href=quote_pdf_url`, `target="_blank"`, `rel="noopener"`); hidden when `features.quotes` is false.

- [ ] **Step 1: Write the failing tests** — applied deal row shows "Create quote"; clicking POSTs `/api/v1/deals/{id}/quote` and the row then shows a link named "Quote PDF ↗" with `href="/api/v1/deals/{id}/quote/pdf"`; blocked rows have no button; flag off → no button.
- [ ] **Step 2: Run to verify failure** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test -- deals` · Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass + build** — `cd frontend && PATH=/opt/homebrew/bin:$PATH npm test && PATH=/opt/homebrew/bin:$PATH npm run build` · Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/dashboard/deals frontend/src/lib
git commit -m "feat: create and open Stripe quotes from Deal Desk" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- frontend/src/app/dashboard/deals frontend/src/lib
```

---
### Task 25: Self-serve rehearsal (`make rehearse-selfserve`, live)

**Track:** backend · **Depends on:** 1–13, 17, and 19 / 21 / 23 unless cut

**Files:**
- Create: `backend/scripts/rehearse_selfserve.py`, `backend/tests/test_rehearse_selfserve.py`
- Modify: `Makefile` (`rehearse-selfserve` target, `.PHONY`), `.env.example` (`SELF_SERVE_STRIPE_KEY=` with the comment "test key of a SECOND Stripe sandbox; type it into .env yourself"), `README.md` (one paragraph)

**Interfaces:**
- Consumes: every HTTP API above (`httpx` against `MP_URL`, default `http://localhost:8000`), `sdk/python/marginpulse.py` (`record_usage`), and `Clock`, `poll`, `RehearsalError`, `say` reused from `scripts/rehearse.py`.
- Produces: `run(client: httpx.Client, *, stripe_key: str, clock: Clock | None = None, sdk_factory=MarginPulse) -> float` (elapsed seconds) and `main() -> int`. Journey (spec §1): register "Rehearsal Co {unix}" → add teammate (finance admin) → connect `SELF_SERVE_STRIPE_KEY` → create plans "Growth" (tokens, send-invoice net-30, fee 1,000¢, tiers 1,000,000 @ 2,000 micros, ∞ @ 1,500 micros) and "Card" (tokens, card) → Checkout link for "Card" (assert `url` starts `https://checkout.stripe.com/`) → Add customer on "Growth" with `test_clock: true` and a US address → create API key → `record_usage` 3 events totalling 1,030,000 tokens with costs → poll `/margin/customers` until the customer's `margin_bps` is not null (180 s), print "time to first margin: {n}s" (target < 180 s) → [D] set alert 1,000,000 and poll `/margin/customers` `alerts` (300 s) → set mode enforce → 90% discount → status `blocked`, override request, teammate approves → `overridden` → [F] create quote and GET its PDF (bytes start `%PDF-`) → `POST /demo/advance-clock` → poll `/invoices` until the row is `sent`, `held` or `paid` (600 s); `held` → `POST /invoices/{id}/correct` and poll to `sent` → assert `footer_text` starts "Verified against the usage ledger by MarginPulse" → `GET /audit/verify` both `ok` → print `SELF-SERVE REHEARSAL OK in {n}s`. Steps of an extra whose `me.tenant.features` flag is false print "skipped (feature off)". The key is read from the environment, sent only in the PUT body, and never printed; a key containing `_live_` exits 1 before any request.
- Produces (Makefile): `rehearse-selfserve:` `@$(LOAD_ENV); if [ -z "$$SELF_SERVE_STRIPE_KEY" ]; then echo "SELF_SERVE_STRIPE_KEY missing in .env"; exit 1; fi; cd backend && $(PY) -m scripts.rehearse_selfserve`.

- [ ] **Step 1: Write the failing tests** (`httpx.MockTransport` answering each endpoint in order, fake SDK, instant `Clock`)

```python
def test_happy_path_prints_ok(capsys):           # run(...) completes; main-style output ends with "SELF-SERVE REHEARSAL OK in"
def test_key_is_never_printed(capsys):           # "sk_test_rehearsal" not in captured stdout/stderr
def test_live_key_refused_before_any_request():  # main() with SELF_SERVE_STRIPE_KEY="sk_live_x" → 1, transport saw 0 requests
def test_flag_off_extras_are_skipped(capsys):    # me.tenant.features all false → output contains "skipped (feature off)" 3 times, still OK
def test_timeout_reports_last_state(capsys):     # invoice never leaves "waiting" → exit 1, "SELF-SERVE REHEARSAL FAILED: timeout waiting for invoice"
```

- [ ] **Step 2: Run to verify failure** — `cd backend && ../.venv/bin/python -m pytest tests/test_rehearse_selfserve.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement the script, Makefile target, `.env.example` and README lines.**
- [ ] **Step 4: Run to verify pass** — `cd backend && ../.venv/bin/python -m pytest -q` · Expected: all PASS.
- [ ] **Step 5: Live run** (the user has put `SELF_SERVE_STRIPE_KEY` and `MARGINPULSE_SECRET_KEY` in `.env`) — `make dev` then `make rehearse-selfserve` · Expected: last line `SELF-SERVE REHEARSAL OK in …s`, "time to first margin" under 180 s; in the second sandbox's dashboard the Growth invoice is `open` with the footer "Verified against the usage ledger by MarginPulse · ledger #…" and custom field "Usage verified: MarginPulse". On failure: fix in the owning task's files and rerun; do not edit expected values to pass.
- [ ] **Step 6: Commit**

```bash
git add backend/scripts/rehearse_selfserve.py backend/tests/test_rehearse_selfserve.py Makefile .env.example README.md
git commit -m "chore: live self-serve rehearsal" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- backend/scripts/rehearse_selfserve.py backend/tests/test_rehearse_selfserve.py Makefile .env.example README.md
```

---

### Task 26: Aurva regression (`make rehearse`, live) + full test pass

**Track:** backend · **Depends on:** 25 and every merged frontend task

**Files:**
- Modify: none expected. A failure is fixed in the owning task's files (backend or frontend track writer) with its own test first.

**Interfaces:**
- Consumes: the whole branch.
- Produces: evidence that success criterion 1 holds (`REHEARSAL OK`, no behaviour change) and every suite is green.

- [ ] **Step 1: Full local suites** — `make test` · Expected: backend, frontend (Node ≥ 24.15), Node SDK and Python SDK suites all PASS.
- [ ] **Step 2: Migration round trip on a copy of the demo DB** — `cd backend && cp marginpulse.db /tmp/mp-check.db && DATABASE_URL=sqlite:////tmp/mp-check.db ../.venv/bin/python -m alembic upgrade head && DATABASE_URL=sqlite:////tmp/mp-check.db ../.venv/bin/python -m alembic downgrade 0006_margin_guard && DATABASE_URL=sqlite:////tmp/mp-check.db ../.venv/bin/python -m alembic upgrade head` · Expected: no errors.
- [ ] **Step 3: Aurva live rehearsal** — `make demo-reset && make dev` then `make rehearse` · Expected: final line `REHEARSAL OK in …s`; Bluefin held for exactly the 20 injected minutes, corrected, paid; Lantern paid with 30% off; Northwind paid; Bluefin's paid invoice in Stripe shows the verified footer.
- [ ] **Step 4: Self-serve again on the same stack** — `make rehearse-selfserve` · Expected: `SELF-SERVE REHEARSAL OK`, and a following `make rehearse` after another `make demo-reset` still prints `REHEARSAL OK` (the two journeys don't interfere).
- [ ] **Step 5: Commit** — only if Steps 1–4 needed fixes: commit those files with a pathspec and the trailer, message `fix: <what broke> found by rehearsal`. Otherwise nothing to commit.

---

## Resolved spec ambiguities (binding for executors)

1. **Plan unit selection:** the spec gives no unit endpoint; the first `POST /plans` carries `unit` (+ `unit_label` for custom) and sets it; later plans may omit it, a different unit is 409 (Task 6).
2. **`up_to_display`:** a quantity in the unit people read (minutes, tokens, requests, items), which equals meter units for all four units, so it is stored as tier `up_to` unchanged (Task 6).
3. **Chain payload:** `unit`, `raw_quantity`, `costs_json` join the hash payload only for rows with `costs_json` (usage endpoint); voice rows hash exactly as before so existing chains still verify (Task 8).
4. **Customer via Checkout in the rehearsal:** Checkout cannot attach a test clock or be completed headless, so the rehearsal creates the Checkout link and drives the period with an Add-customer net-30 customer on a test clock (`test_clock: true`, demo console only) (Tasks 12, 25).
5. **Released invoices:** get the "Released by …" footer but no "Usage verified" custom field, which would be untrue (Task 17).
6. **Footer for Aurva:** (A) applies to every tenant; a footer failure never blocks the charge (Task 17).
7. **Portal configuration:** created on first portal use (spec §6) rather than at connect time (spike Q5 suggestion), so accounts that never use B are not changed (Task 17).
8. **Restricted keys:** `Account.retrieve()` 403 falls back to a meters read; the account name then comes from an optional label (spike Q8) (Task 4).
9. **Connected-at:** `tenants.stripe_connected_at` is added beyond the spec's column list to answer `connected_at` (Task 1).
10. **Plan edits:** archived prices stay priceable through `pricing_plans.previous_prices`, so existing subscriptions on old prices still verify and import (Tasks 6, 12, 13).
11. **Plan builder scope:** self-serve tenants only; seeded tenants keep `make stripe-bootstrap` (Task 6).
12. **Quote PDF:** served through `GET /deals/{id}/quote/pdf` because Stripe's PDF needs the secret key (Task 23).

## Spec coverage

| Spec § | Requirement | Task(s) |
|---|---|---|
| §1 Goal, success criteria | Aurva `REHEARSAL OK`; `SELF-SERVE REHEARSAL OK`; < 3 min to margin | 25, 26 (time printed in 25) |
| §1 Non-goals | no Connect/OAuth, SSO, live mode, multi-currency, multi-unit | Global Constraints, 4, 6 |
| §2 `tenants` table + back-fill | columns, seeded Aurva row, upgrade back-fill | 1 |
| §2 Registration | register, defaults, ≥ 10 chars, unique email, rate limit, login-shaped response | 2 |
| §2 Teammates | `POST/GET /team`, temp password once, R3 second admin | 2, 14 |
| §3 Connect Stripe | test-only, validate, Fernet, `MARGINPULSE_SECRET_KEY`, make refuses, never returned, DELETE | 1, 4 |
| §3 Restricted-key permission list | Setup / onboarding hint | 15 |
| §3 Gateway resolution | own key / platform key / 409; worker per tenant; keys never logged | 3, 9 |
| §3 Event pull | 5 s, types, oldest first, dedupe, cursor, failure isolation, shared account | 11 |
| §4 Units | four units, per, billable quantity, meter values | 5, 8 |
| §4 Precision | micros tiers, migration, half-up per line, byte-identical | 5 |
| §4 Stripe price mapping | `unit_amount_decimal`, `up_to` in meter units, flat fee price | 5, 6 |
| §4 Plan builder | POST/PUT/GET, meter/product/prices idempotent, 1–3 plans, archive on edit | 6, 7 |
| §5 Usage endpoint | 500 max, validation, duplicate/rejected, `/calls` unchanged | 8 |
| §5 Ledger + chain | `unit`, `raw_quantity`, `costs_json`, `billable_units` alias | 8 |
| §5 Margin per unit | cost basis × per, revenue with per, policy names kept, unit labels | 10, 16 |
| §5 SDKs + snippets | `record_usage` / `recordUsage`; cURL/Python/Node snippets per unit | 8, 15, 16 |
| §6 Checkout per tenant | tenant gateway, chosen plan, metadata tenant id | 12 |
| §6 Add customer (net-30) | Stripe customer with address, send-invoice subscription | 12, 15 |
| §6 Import | per-tenant plans | 12 |
| §6 (B) Portal | `POST /customers/{id}/portal`, configuration on first use, "Portal link ↗" | 17, 18 |
| §7 R4 per tenant | tenant gateway, plans, `per`, exact quantity and amount | 9, 13 |
| §7 (A) Footer | footer text, custom field, before finalize, hosted page/PDF | 17, 18 |
| §7 (G) Send-invoice | finalize + send, `sent → paid`, due date | 13, 16 |
| §7 (C) Cancel at source | reconcile endpoint, demo stripe-sync, adjustments, audit, before period close | 19, 20 |
| §8 (D) Usage alerts | PUT alert, Stripe alert, triggered event, audit, banner | 21, 22 |
| §9 R1–R3 unit-aware; reprice ≥ 2 plans | labels, hidden reprice | 10, 16 |
| §9 (F) Quotes | create/finalize, coupon, PDF link, change still applied by MarginPulse | 23, 24 |
| §10 Screens | Register, Onboarding, Plans, Team, unit labels, row actions, drawer, reconciliation, quotes | 7, 14, 15, 16, 18, 20, 22, 24 |
| §11 Testing | fakes per new gateway call, isolation, money, rehearsals | every task; 13 (`test_isolation.py`); 5; 25, 26 |
| §12 Build order + cut lines | T0 → Core 1–5 → Extras A+B, C, D, F → rehearsals; cut F, D, C via flags | Task Index, 0, 19–24 |
| §13 Security | test-only, encrypted, never returned/logged, secret rotation documented, rate limits, tenant-scoped, event mapping, no secrets to frontend/SDK | 1, 2, 3, 4, 11, 13 |
