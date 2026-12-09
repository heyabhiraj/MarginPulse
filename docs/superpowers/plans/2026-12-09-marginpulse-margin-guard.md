# MarginPulse Margin Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn MarginPulse into a margin guard for voice-AI vendors: ingest per-call cost + usage, meter minutes into Stripe, block below-floor discounts/plan changes, and hold every usage invoice until it matches the call ledger — demoable end to end in a Stripe sandbox on Sun 13 Dec 2026.

**Architecture:** Evolve the existing FastAPI + PostgreSQL + Next.js repo in place. New backend services live in focused modules (`money`, `chain`, `calls`, `metering`, `margin`, `policy`, `deals`, `verification`, `webhooks`) behind thin routers; only `stripe_gateway.py` talks to Stripe, through a Protocol that tests replace with a fake. A separate worker process sends meter batches and rechecks waiting invoices. The dashboard becomes a routed app shell implementing the UX spec.

**Tech Stack:** Python 3.12, FastAPI 0.121.3, SQLAlchemy 2.0.44, Alembic 1.17.2, stripe-python 14.0.1, pytest 9.0.1; Next.js 15.5.29, React 19.2.0, Vitest; Node 20+ (`node --test`) for the Node SDK; Stripe CLI for local webhooks.

**Spec:** `docs/superpowers/specs/2026-12-09-marginpulse-margin-guard-design.md` (product + technical) and `docs/superpowers/specs/2026-12-09-marginpulse-ux-design.md` (UX/UI). Visual reference: `docs/design/prototype.html`.

## Global Constraints

- No new backend runtime dependencies; no new frontend npm dependencies (no chart/UI libraries — CSS/SVG only).
- Backend tests run on Python ≥ 3.12 (the laptop's system Python is 3.9): `python3.12 -m venv .venv && . .venv/bin/activate && pip install -r backend/requirements.txt`, or `docker compose run --rm backend pytest -q`.
- Money is integers only in new code: **cents** for prices/revenue, **micros** (1 USD = 1,000,000) for costs, **bps** for percentages. Never `float` for money.
- Only `backend/app/stripe_gateway.py` imports `stripe` in new code.
- Every new table carries `tenant_id`; every query filters by it.
- Policy defaults (spec §5, §8): `floor_bps=2500`, `at_risk_band_bps=500`, `notice_days=14`, `default_cost_micros_per_min=60000`, `min_basis_minutes=500`; `MIN_BILLABLE_SECONDS=10`; max 500 call records per request; verification recheck every 30 s, max wait 3000 s; meter retry backoff `min(2**attempts, 300)` s, `dead` after 8 attempts.
- Plans (spec §6): platform fee 50,000¢/month; `standard` tiers 10,000 @ 12¢ · 50,000 @ 10¢ · ∞ @ 9¢; `premium` 18¢ · 16¢ · 14¢. Lookup keys `mp_platform_fee_v1`, `mp_minutes_standard_v1`, `mp_minutes_premium_v1`. Meter event name `voice_minutes`.
- Demo actors (fictional only): tenant `aurva`, users `finance@aurva.example` (finance_admin) / `sales@aurva.example` (deal_desk); end customers `cc_bluefin` Bluefin Health (US), `cc_lantern` Lantern Retail (US), `cc_northwind` Northwind Insurance (GB); `cc_harbor` Harbor Telecare (GB) via Checkout.
- UI copy and status labels exactly as UX spec §5 (S3, S4) and §7. Status shown as icon + label, never color alone.
- Demo endpoints exist only when `APP_ENV=development` and `DEMO_CONSOLE=true` (otherwise 404).
- Commit after every task on branch `feat/margin-guard`; never commit `Ref_document/` or `.env`.

## Review Focus

1. **Invoice webhook for a customer MarginPulse does not manage** (legacy self-billing or another product) → expected: `200`, ignored, no hold. Test: Task 12 `test_invoice_created_for_unknown_customer_is_ignored`.
2. **`invoice.created` delivered twice (Stripe retry)** → expected: one verification row, `hold_invoice` and `finalize_and_pay` called once. Test: Task 11 `test_on_invoice_created_is_idempotent`.
3. **The same `call_id` twice inside one request** → expected: first `accepted`, second `duplicate`, no 500. Test: Task 5 `test_duplicate_call_id_within_one_batch`.
4. **Customer on a Stripe test clock** → expected: R2 dates computed from the clock's time, not wall time. Test: Task 10 `test_reprice_uses_customer_clock_time`.
5. **Worker dies after claiming a batch but before sending** → expected: next tick sends the same batch with the same identifier; calls are not re-batched. Test: Task 6 `test_claimed_unsent_batch_is_resent_with_same_identifier`.

---

## File Structure

```
backend/app/
  money.py            NEW  integer money: USD→micros, graduated tiers, percent-off, billable minutes
  chain.py            NEW  per-tenant hash chains (append, verify, payload builders)
  audit.py            NEW  record_audit()
  deps.py             NEW  auth dependencies moved out of main.py + Principal/roles
  stripe_gateway.py   NEW  StripeGateway Protocol, dataclasses, LiveStripeGateway, get_gateway()
  calls.py            NEW  call-record validation + ingestion
  metering.py         NEW  claim meter batches, send with backoff/dead-letter
  catalog.py          NEW  ensure meter/prices/plans; seed demo clock + customers
  margin.py           NEW  cost basis, per-customer snapshot, statuses
  policy.py           NEW  pure R1/R2 functions + explanations
  deals.py            NEW  evaluate/submit/override (R1–R3)
  verification.py     NEW  R4 state machine
  webhooks.py         NEW  Stripe event dispatcher (legacy handling moved here)
  demo.py             NEW  simulator, stripe-sync, duplicate injection, clock advance
  worker.py           NEW  background loop (metering, verification recheck, legacy outbox)
  routers/{__init__,calls,margin,deals,invoices,audit,setup,demo}.py   NEW thin HTTP layers
  models.py           MOD  new tables + DashboardUser.role
  config.py           MOD  new settings
  main.py             MOD  include routers, use deps, webhook → dispatcher, remove in-process meter worker, configurable rate limit, seed sales user
backend/migrations/versions/0006_margin_guard.py   NEW
backend/scripts/{__init__,spike_stripe_cycle,stripe_bootstrap,rehearse}.py   NEW
backend/tests/{conftest,fakes,factories}.py + test_*.py per task   NEW
sdk/python/marginpulse.py, sdk/python/test_marginpulse.py          NEW
sdk/node/marginpulse.mjs, sdk/node/marginpulse.d.ts, sdk/node/marginpulse.test.mjs, sdk/README.md   NEW
mcp-server/server.py  MOD  margin/deal tools
frontend/src/lib/{api,types,format,usePoll}.ts                      NEW
frontend/src/components/*.tsx                                       NEW (see Task 17)
frontend/src/app/dashboard/layout.tsx + pages per route             NEW
frontend/src/app/dashboard/import/page.tsx                          MOVED from dashboard/page.tsx
frontend/src/app/globals.css                                        MOD tokens + components
docker-compose.yml, .env.example, Makefile, README.md, docs/one-pager.md, docs/spike-notes.md   MOD/NEW
```

Estimated effort (human hours): T1 1.5 · T2 0.5 · T3 1.5 · T4 1 · T5 2 · T6 2 · T7 1.5 · T8 1.5 · T9 1 · T10 2 · T11 2.5 · T12 1 · T13 1.5 · T14 1.5 · T15 1 · T16 0.5 · T17 2 · T18 1.5 · T19 1.5 · T20 1.5 · T21 1.5 · T22 1.5 ≈ **33 h**. Cut line if behind on Friday night: drop T15, T16, `sync-stripe` (T13), presenting mode (T21).

---

### Task 1: Stripe sandbox spike (retire the demo's biggest risk first)

Exploratory — no TDD. Output is facts, recorded in `docs/spike-notes.md`, that later tasks depend on.

**Files:**
- Create: `backend/scripts/__init__.py` (empty), `backend/scripts/spike_stripe_cycle.py`, `docs/spike-notes.md`
- Modify: `.env.example` (add `STRIPE_API_VERSION=`)

**Interfaces:**
- Produces: confirmed values for `STRIPE_API_VERSION`; confirmed field paths for subscription item periods, invoice line price (`pricing.price_details.price` or other), line `quantity`/`amount`/`period`; confirmed that an `InvoiceItem` with negative `amount` can be added to a held draft; confirmed advance target `period_end + 600` lands inside the draft window.

- [ ] **Step 1: Write `spike_stripe_cycle.py`** — uses `stripe.StripeClient(STRIPE_SECRET_KEY)`; prints `stripe.api_version`; creates (lookup keys prefixed `spike_`) a meter `spike_voice_minutes` (sum, payload key `stripe_customer_id`), a $500 licensed price and a graduated metered price (12¢/10¢/9¢); a test clock frozen at now; a customer on the clock with `payment_method="pm_card_visa"` set as `invoice_settings.default_payment_method`; a subscription with both prices. Sends one meter event `value=120` with identifier `spike-1` and again with the same identifier (dedupe check). Polls `billing.meters.event_summaries` until the total is 120 (timeout 180 s). Advances the clock to `item.current_period_end + 600`, polls until `status == "ready"`. Lists the customer's invoices, prints the draft's `billing_reason`, `status`, each line's JSON. Updates it `auto_advance=False`, adds an invoice item `amount=-100` with metadata `{"marginpulse_verification": "<invoice id>"}`, finalizes (`auto_advance=False`), pays, prints final status and `charge.payment_method_details.card.last4`. Ends with `print("SPIKE OK")`.

- [ ] **Step 2: Run it against the sandbox**

Run (with `stripe listen --forward-to localhost:8000/api/v1/billing/webhook` in another terminal to also see `invoice.created` arrive): `cd backend && STRIPE_SECRET_KEY=sk_test_… python -m scripts.spike_stripe_cycle`
Expected: invoice printed with `billing_reason: subscription_cycle`, `status: draft`; usage line quantity `120`, amount `1440`; final `status: paid`, last4 `4242`; last line `SPIKE OK`.

- [ ] **Step 3: Record findings in `docs/spike-notes.md`** — API version string; exact JSON paths for: subscription item period start/end, line price id, line period, line quantity/amount; whether the duplicate identifier was deduped; seconds from meter event to summary visibility; whether `stripe listen` received `invoice.created`. Set `STRIPE_API_VERSION=<printed version>` in `.env.example`. If any assumption failed, write the workaround here and update the affected task before starting it.

- [ ] **Step 4: Commit**

```bash
git add backend/scripts docs/spike-notes.md .env.example
git commit -m "chore: stripe sandbox spike for metered tiers, test clock and held invoices"
```

---

### Task 2: Integer money and graduated tiers

**Files:**
- Create: `backend/app/money.py`
- Test: `backend/tests/test_money.py`

**Interfaces:**
- Produces: `MICROS_PER_USD = 1_000_000`, `MICROS_PER_CENT = 10_000`, `MIN_BILLABLE_SECONDS = 10`, `MAX_COMPONENT_MICROS = 10_000 * MICROS_PER_USD`; `@dataclass(frozen=True) class Tier: up_to: int | None; unit_amount_cents: int`; `parse_usd_to_micros(value: str | int | float) -> int`; `graduated_charge_cents(quantity: int, tiers: Sequence[Tier]) -> int`; `tiers_from_json(data: list[dict]) -> tuple[Tier, ...]`; `tiers_to_json(tiers: Sequence[Tier]) -> list[dict]`; `apply_percent_off_cents(amount_cents: int, percent_off: int) -> int` (floor); `billable_minutes(duration_seconds: int) -> int`; `margin_bps(revenue_cents: int, cost_micros: int) -> int | None` (round half up; `None` when revenue is 0).

- [ ] **Step 1: Write the failing tests**

```python
from app.money import (Tier, apply_percent_off_cents, billable_minutes, graduated_charge_cents,
                       margin_bps, parse_usd_to_micros, tiers_from_json)
import pytest

STANDARD = (Tier(10_000, 12), Tier(50_000, 10), Tier(None, 9))
PREMIUM = (Tier(10_000, 18), Tier(50_000, 16), Tier(None, 14))

@pytest.mark.parametrize("qty,expected", [(0, 0), (10_000, 120_000), (18_010, 200_100), (40_120, 421_200), (60_050, 610_450)])
def test_graduated_standard(qty, expected):
    assert graduated_charge_cents(qty, STANDARD) == expected

def test_graduated_premium():
    assert graduated_charge_cents(40_120, PREMIUM) == 661_920

def test_tiers_roundtrip_json():
    assert tiers_from_json([{"up_to": 10000, "unit_amount_cents": 12}, {"up_to": None, "unit_amount_cents": 9}]) == (Tier(10000, 12), Tier(None, 9))

@pytest.mark.parametrize("raw,micros", [("0.0690", 69_000), (0.5, 500_000), ("1", 1_000_000), (0, 0)])
def test_parse_usd(raw, micros):
    assert parse_usd_to_micros(raw) == micros

@pytest.mark.parametrize("raw", ["0.1234567", "-1", "NaN", "Infinity", "abc", "10000.000001", True])
def test_parse_usd_rejects(raw):
    with pytest.raises(ValueError):
        parse_usd_to_micros(raw)

def test_percent_off_floors_to_cent():
    assert apply_percent_off_cents(471_200, 10) == 424_080
    assert apply_percent_off_cents(660_450, 30) == 462_315

@pytest.mark.parametrize("seconds,minutes", [(0, 0), (9, 0), (10, 1), (60, 1), (61, 2), (412, 7)])
def test_billable_minutes(seconds, minutes):
    assert billable_minutes(seconds) == minutes

def test_margin_bps():
    assert margin_bps(471_200, 40_120 * 125_000) == -643
    assert margin_bps(660_450, 60_050 * 45_000) == 5908
    assert margin_bps(0, 10) is None
```

- [ ] **Step 2: Run to verify failure** — Run: `cd backend && pytest tests/test_money.py -v` · Expected: FAIL (`ModuleNotFoundError: app.money`).
- [ ] **Step 3: Implement `backend/app/money.py`** — `parse_usd_to_micros` uses `Decimal(str(value))`, rejects `bool`, non-finite, negative, > 6 decimal places (`exponent < -6`), and > `MAX_COMPONENT_MICROS`. `margin_bps` uses `Decimal` with `ROUND_HALF_UP` on `(revenue_cents*10_000 - cost_micros) * 10_000 / (revenue_cents*10_000)`.
- [ ] **Step 4: Run to verify pass** — Run: `cd backend && pytest tests/test_money.py -v` · Expected: all PASS.
- [ ] **Step 5: Commit** — `git add backend/app/money.py backend/tests/test_money.py && git commit -m "feat: integer money helpers and graduated tier math"`

---

### Task 3: Schema, settings, gateway contract and test fixtures

**Files:**
- Modify: `backend/app/models.py` (append new models; `DashboardUser.role`, drop `unique=True` on `DashboardUser.customer_id`), `backend/app/config.py`, `backend/app/main.py` (rate limit from settings; seed sales user in `initialize_database` when `app_env == "development"`), `.env.example`
- Create: `backend/migrations/versions/0006_margin_guard.py`, `backend/app/clock.py`, `backend/app/stripe_gateway.py` (Protocol + dataclasses + `get_gateway` only), `backend/tests/conftest.py`, `backend/tests/fakes.py`, `backend/tests/factories.py`
- Test: `backend/tests/test_schema.py`

**Interfaces:**
- Produces (models, exact class → table): `EndCustomer`→`end_customers`, `Call`→`calls`, `MeterBatch`→`meter_batches`, `PricingPlan`→`pricing_plans`, `MarginPolicy`→`margin_policies`, `DealRequest`→`deal_requests`, `InvoiceVerification`→`invoice_verifications`, `AuditEvent`→`audit_events`, `ChainHead`→`chain_heads`; columns exactly as spec §8 (money columns `BigInteger`; timestamps `DateTime(timezone=True)` except `meter_batches.meter_timestamp`, `next_attempt_at` which are `Integer` unix seconds; `end_customers.period_start/period_end` are `Integer` unix seconds).
- Produces (settings): `stripe_api_version: str | None = None`, `voice_meter_event_name: str = "voice_minutes"`, `demo_console: bool = False`, `rate_limit_per_minute: int = 600`, `worker_interval_seconds: float = 2.0`, `verification_recheck_seconds: int = 30`, `verification_max_wait_seconds: int = 3000`, `demo_sales_email: str = "sales@aurva.example"`, `demo_sales_password: str = "mp_demo_password_change_me"`.
- Produces (`stripe_gateway.py`):
  ```python
  @dataclass(frozen=True)
  class SubscriptionInfo: id: str; customer: str; status: str; price_ids: tuple[str, ...]; period_start: int; period_end: int; test_clock: str | None
  @dataclass(frozen=True)
  class InvoiceLine: id: str; price_id: str | None; quantity: int; amount_cents: int; period_start: int; period_end: int; metadata: dict
  @dataclass(frozen=True)
  class InvoiceInfo: id: str; customer: str; status: str; billing_reason: str; total_cents: int; lines: tuple[InvoiceLine, ...]; card_last4: str | None
  class StripeGateway(Protocol):
      def account_summary(self) -> dict: ...                       # {"id": str, "livemode": bool}
      def customer_now(self, stripe_customer_id: str) -> int: ...   # test-clock frozen_time or wall clock
      def send_meter_event(self, *, event_name: str, stripe_customer_id: str, value: int, identifier: str, timestamp: int) -> None: ...
      def meter_event_total(self, *, meter_id: str, stripe_customer_id: str, start: int, end: int) -> int: ...
      def ensure_meter(self, *, event_name: str, display_name: str) -> str: ...
      def ensure_price(self, *, lookup_key: str, product_name: str, spec: dict) -> str: ...
      def create_test_clock(self, *, name: str, frozen_time: int) -> str: ...
      def create_customer(self, *, name: str, email: str | None, metadata: dict, test_clock: str | None, payment_method: str | None) -> str: ...
      def create_subscription(self, *, customer: str, price_ids: list[str], metered_price_ids: list[str], metadata: dict) -> SubscriptionInfo: ...
      def get_subscription(self, subscription_id: str) -> SubscriptionInfo: ...
      def list_managed_subscriptions(self, *, price_ids: list[str]) -> list[SubscriptionInfo]: ...
      def advance_clock(self, *, clock_id: str, to: int) -> None: ...
      def create_coupon(self, *, percent_off: int, duration: str, name: str, idempotency_key: str) -> str: ...
      def apply_coupon(self, *, subscription_id: str, coupon_id: str) -> None: ...
      def schedule_plan_change(self, *, subscription_id: str, new_price_ids: list[str], effective_at: int, idempotency_key: str) -> str: ...
      def get_invoice(self, invoice_id: str) -> InvoiceInfo: ...
      def hold_invoice(self, invoice_id: str) -> None: ...
      def add_invoice_item(self, *, customer: str, invoice_id: str, amount_cents: int, description: str, metadata: dict) -> str: ...
      def finalize_and_pay(self, invoice_id: str) -> InvoiceInfo: ...
      def create_checkout_session(self, *, price_ids: list[str], metered_price_ids: list[str], success_url: str, cancel_url: str, metadata: dict) -> str: ...
  def get_gateway() -> StripeGateway  # FastAPI dependency; Task 6 returns LiveStripeGateway; raises HTTPException(503, "Stripe is not configured") without a key
  ```
- Produces (`clock.py`): `get_now() -> datetime` (UTC, tz-aware) — the FastAPI dependency every new route uses for "now"; tests override it.
- Produces (tests): fixtures `db_engine`, `db`, `fake_stripe` (`FakeStripeGateway`: records every call in `self.calls: list[tuple[str, dict]]`, has settable `self.now` (default `ts("2026-12-10")`), `self.invoices: dict[str, InvoiceInfo]`, `self.fail_next: dict[str, Exception]`, idempotent `ensure_*` by key, ids like `coupon_1`; helpers `add_draft_invoice(id, customer, quantity, amount_cents, period_start, period_end, billing_reason="subscription_cycle", price_id="price_std")` and `add_subscription(id, customer, price_ids, period_start, period_end)`; `add_invoice_item` appends a line carrying its `metadata` to that invoice; `finalize_and_pay` returns status `paid`, last4 `4242`; `meter_event_total` returns the sum of values sent for that customer), `tenant` (seeds tenant `aurva`: `MarginPolicy(enforcement_mode="enforce", stripe_meter_id="mtr_test")`, plans `standard`/`premium` with price ids `price_platform`, `price_std`, `price_prem`, end customers `bluefin`/`lantern`/`northwind` with `stripe_customer_id="cus_<name>"`, `stripe_subscription_id="sub_<name>"`, `period_start=ts("2026-12-10")`, `period_end=ts("2027-01-10")`, users finance/sales with password `test-password`, API key `aurva-test-key`; returns `SimpleNamespace(tenant_id, customers, plans, api_key)`), `api` (TestClient with `get_db`, `get_gateway` and `get_now` overridden — `get_now` returns `2026-12-20T00:00Z`; helper `api.login(email)`); `factories.ts(date_str) -> int`; `factories.add_calls(db, ec, *, minutes: int, cost_micros_per_min: int, calls: int = 10, started_at: datetime | None = None, batch_status: str | None = None, meter_timestamp: int | None = None) -> list[Call]`.

- [ ] **Step 1: Write the failing test**

```python
from sqlalchemy import inspect
from alembic import command
from alembic.config import Config

NEW_TABLES = {"end_customers", "calls", "meter_batches", "pricing_plans", "margin_policies",
              "deal_requests", "invoice_verifications", "audit_events", "chain_heads"}

def test_migration_0006_creates_tables(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path/'m.db'}"
    cfg = Config("alembic.ini"); cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    command.upgrade(cfg, "head")
    from sqlalchemy import create_engine
    insp = inspect(create_engine(url))
    assert NEW_TABLES <= set(insp.get_table_names())
    assert "role" in {c["name"] for c in insp.get_columns("dashboard_users")}

def test_tenant_fixture_seeds_demo_world(tenant, db):
    from app.models import EndCustomer, PricingPlan
    assert {c.external_ref for c in db.query(EndCustomer)} == {"cc_bluefin", "cc_lantern", "cc_northwind"}
    assert db.get(PricingPlan, ("aurva", "standard")).platform_fee_cents == 50_000
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_schema.py -v` · Expected: FAIL (missing tables / fixtures).
- [ ] **Step 3: Implement models, migration (`revision="0006_margin_guard"`, `down_revision="0005_shared_rate_limits"`, `batch_alter_table` for the `dashboard_users` changes so SQLite works), settings, `stripe_gateway.py` contract, fixtures, fakes, factories.** In `main.py`: replace the literal `120` with `settings.rate_limit_per_minute`; in `initialize_database` (development only) upsert `DashboardUser(customer_id=settings.demo_customer_id, email=settings.demo_sales_email, role="deal_desk")`. Set `.env.example`: `DEMO_CUSTOMER_ID=aurva`, `DEMO_EMAIL=finance@aurva.example`, plus every new setting.
- [ ] **Step 4: Run to verify pass, and the legacy suite** — `cd backend && pytest -q` · Expected: all PASS (30 legacy + new).
- [ ] **Step 5: Commit** — `git add backend .env.example && git commit -m "feat: margin guard schema, settings, Stripe gateway contract and test fixtures"`

---

### Task 4: Hash chain and audit log (R5)

**Files:**
- Create: `backend/app/chain.py`, `backend/app/audit.py`
- Test: `backend/tests/test_chain.py`

**Interfaces:**
- Consumes: `ChainHead`, `Call`, `AuditEvent` (Task 3).
- Produces: `GENESIS = "0" * 64`; `canonical_json(data: dict) -> str` (`sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str`); `append_link(db, *, tenant_id: str, chain: Literal["calls", "audit"], payload: dict) -> tuple[str, str]` → `(prev_hash, row_hash)` with `row_hash = sha256(f"{prev}|{canonical_json(payload)}")`, locks the `ChainHead` row (`with_for_update()` on PostgreSQL), increments `length`; `call_payload(call: Call) -> dict` (fields: `call_id, end_customer_id, started_at` ISO, `duration_seconds, billable_minutes, cost_*_micros ×4, payload_hash`); `audit_payload(event: AuditEvent) -> dict` (`actor, actor_kind, action, subject_type, subject_id, details_json, created_at` ISO); `@dataclass ChainReport(ok: bool, length: int, broken_at_id: int | None)`; `verify_chain(db, *, tenant_id: str, chain: str) -> ChainReport`; `record_audit(db, *, tenant_id: str, actor: str, actor_kind: Literal["user", "api", "agent", "system"], action: str, subject_type: str, subject_id: str, details: dict, request_id: str | None = None) -> AuditEvent` (sets `created_at` before hashing; does not commit).

- [ ] **Step 1: Write the failing tests**

```python
from app.audit import record_audit
from app.chain import GENESIS, verify_chain
from app.models import AuditEvent

def _three(db, tenant):
    for i in range(3):
        record_audit(db, tenant_id=tenant.tenant_id, actor="system", actor_kind="system", action=f"test.{i}",
                     subject_type="test", subject_id=str(i), details={"i": i})
    db.commit()

def test_audit_events_chain_and_verify(db, tenant):
    _three(db, tenant)
    events = db.query(AuditEvent).order_by(AuditEvent.id).all()
    assert events[0].prev_hash == GENESIS
    assert events[1].prev_hash == events[0].row_hash
    assert verify_chain(db, tenant_id=tenant.tenant_id, chain="audit") == ChainReport(ok=True, length=3, broken_at_id=None)

def test_tampering_is_detected(db, tenant):
    _three(db, tenant)
    second = db.query(AuditEvent).order_by(AuditEvent.id).all()[1]
    second.details_json = '{"i": 99}'; db.commit()
    report = verify_chain(db, tenant_id=tenant.tenant_id, chain="audit")
    assert report.ok is False and report.broken_at_id == second.id

def test_chains_are_per_tenant(db, tenant):
    _three(db, tenant)
    assert verify_chain(db, tenant_id="other", chain="audit").length == 0
```
(import `ChainReport` from `app.chain` too.)

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_chain.py -v` · Expected: FAIL (module missing).
- [ ] **Step 3: Implement `chain.py` and `audit.py`.**
- [ ] **Step 4: Run to verify pass** — same command · Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend/app/chain.py backend/app/audit.py backend/tests/test_chain.py && git commit -m "feat: tamper-evident hash chains and audit log"`

---

### Task 5: Auth dependencies and call ingestion API

**Files:**
- Create: `backend/app/deps.py`, `backend/app/calls.py`, `backend/app/routers/__init__.py`, `backend/app/routers/calls.py`
- Modify: `backend/app/main.py` (import `authenticate`, `require_dashboard_user` from `deps`; `app.include_router(calls.router)`)
- Test: `backend/tests/test_calls.py`

**Interfaces:**
- Consumes: `money.parse_usd_to_micros`, `money.billable_minutes`, `chain.append_link`, `chain.call_payload`, models.
- Produces (`deps.py`): `@dataclass(frozen=True) class Principal: tenant_id: str; kind: Literal["user", "api"]; actor: str; role: Literal["finance_admin", "deal_desk", "integration"]`; `current_principal(request: Request, x_api_key: str | None = Header(None, alias="X-API-Key"), db: Session = Depends(get_db)) -> Principal` (API key → `kind="api", role="integration", actor=f"api:{key.name}"`; session → user's email and role; else 401); `require_session(principal) -> Principal` (403 `"This action needs a signed-in user"` for api); `require_finance_admin(principal) -> Principal` (403 `"Only finance admins can do this"`); `authenticate`, `require_dashboard_user` unchanged signatures (moved).
- Produces (`calls.py`): `class CallRecord(BaseModel)` (`call_id` 1–100 chars, `customer` 1–100, `started_at: datetime` tz-aware, `duration_seconds: int` 0–86,400, `costs: dict[Literal["stt","llm","tts","telephony"], str | int | float]` all four required, `attributes: dict = {}` ≤ 2,048 bytes serialized); `@dataclass CallResult(call_id: str, status: Literal["accepted", "duplicate", "rejected"], billable_minutes: int | None = None, error: str | None = None)`; `ingest_calls(db, *, tenant_id: str, records: list[dict], now: datetime) -> list[CallResult]` (validates each record independently; rejects `started_at > now + 5 min`; `payload_hash` = sha256 of canonical JSON of the record; same `call_id` + same hash → duplicate, different hash → rejected `"call_id already recorded with different data"`; sets `MarginPolicy.first_call_at` once; records one audit event `calls.ingested` per request with `{"accepted", "duplicate", "rejected"}` counts; one commit).
- Produces (HTTP): `POST /api/v1/calls` body `{"calls": [...]}` → `200 {"results": [CallResult…]}`; > 500 records → `413`; uses `current_principal` and `now = Depends(get_now)`.

- [ ] **Step 1: Write the failing tests**

```python
def call(i="c1", customer="cc_bluefin", seconds=412, **over):
    body = {"call_id": i, "customer": customer, "started_at": "2026-12-10T14:03:11Z", "duration_seconds": seconds,
            "costs": {"stt": "0.0690", "llm": "0.3795", "tts": "0.3105", "telephony": "0.1035"}}
    return {**body, **over}

def post(api, calls, key="aurva-test-key"):
    return api.post("/api/v1/calls", json={"calls": calls}, headers={"X-API-Key": key})

def test_accepts_and_computes_billable_minutes(api, tenant):
    r = post(api, [call()]).json()["results"][0]
    assert r == {"call_id": "c1", "status": "accepted", "billable_minutes": 7, "error": None}

def test_resend_is_duplicate_and_changed_payload_is_rejected(api, tenant):
    post(api, [call()])
    assert post(api, [call()]).json()["results"][0]["status"] == "duplicate"
    changed = post(api, [call(seconds=500)]).json()["results"][0]
    assert changed["status"] == "rejected" and changed["error"] == "call_id already recorded with different data"

def test_duplicate_call_id_within_one_batch(api, tenant):
    statuses = [r["status"] for r in post(api, [call(), call()]).json()["results"]]
    assert statuses == ["accepted", "duplicate"]

def test_partial_success(api, tenant):
    results = post(api, [call("ok"), call("bad", customer="cc_unknown"), call("neg", costs={"stt": "-1", "llm": "0", "tts": "0", "telephony": "0"})]).json()["results"]
    assert [r["status"] for r in results] == ["accepted", "rejected", "rejected"]
    assert results[1]["error"] == "unknown customer 'cc_unknown'"

def test_short_call_is_free(api, tenant):
    assert post(api, [call(seconds=9)]).json()["results"][0]["billable_minutes"] == 0

def test_future_call_rejected(api, tenant):
    r = post(api, [call("f", started_at="2026-12-20T00:06:00Z")]).json()["results"][0]   # get_now = 2026-12-20T00:00Z
    assert r["status"] == "rejected" and r["error"] == "started_at is in the future"

def test_batch_limit(api, tenant):
    assert post(api, [call(str(i)) for i in range(501)]).status_code == 413

def test_calls_extend_the_chain(api, tenant, db):
    from app.chain import verify_chain
    post(api, [call("a"), call("b")])
    assert verify_chain(db, tenant_id="aurva", chain="calls").length == 2

def test_requires_auth(api, tenant):
    assert post(api, [call()], key="wrong").status_code == 401
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_calls.py -v` · Expected: FAIL (404 on route).
- [ ] **Step 3: Implement `deps.py` (move, don't duplicate, the two auth functions), `calls.py`, router, include it.**
- [ ] **Step 4: Run new + legacy tests** — `cd backend && pytest -q` · Expected: all PASS.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: idempotent call ingestion API with per-record results"`

---

### Task 6: Live Stripe gateway and meter batching worker

**Files:**
- Modify: `backend/app/stripe_gateway.py` (add `LiveStripeGateway`, make `get_gateway` return it), `backend/app/main.py` (remove `meter_worker` task from `lifespan`), `docker-compose.yml` (add `worker` service: same image/env as backend, `command: ["python", "-m", "app.worker"]`, depends on backend healthy)
- Create: `backend/app/metering.py`, `backend/app/worker.py`
- Test: `backend/tests/test_metering.py`

**Interfaces:**
- Consumes: Task 3 contract and models; `audit.record_audit`.
- Produces: `LiveStripeGateway(api_key: str, api_version: str | None)` implementing every Protocol method with `stripe.StripeClient` and the field paths from `docs/spike-notes.md`; `customer_now` returns the clock's `frozen_time` when the customer has `test_clock`, else `int(time.time())`; `claim_batches(db, *, now: int) -> list[MeterBatch]` (groups calls with `billable_minutes > 0` and `meter_batch_id IS NULL` whose end customer has a `stripe_customer_id`, one batch per end customer, `identifier=f"mpb_{batch.id}"`, `meter_timestamp=now`, uses `FOR UPDATE SKIP LOCKED` on PostgreSQL); `@dataclass SendReport(sent: int, failed: int, dead: int)`; `send_due_batches(db, gateway, *, event_name: str, now: int) -> SendReport` (status `pending` and `next_attempt_at <= now`; failure → `attempts += 1`, `next_attempt_at = now + min(2**attempts, 300)`, `last_error` ≤ 1,000 chars; 8th failure → `dead` + audit `meter.batch_dead`); `run_metering_tick(db, gateway, *, now: int) -> SendReport` (send existing due batches **first**, then claim, then send new); `worker.main()` loops every `settings.worker_interval_seconds`: metering tick + legacy `billing.flush_meter_outbox`.

- [ ] **Step 1: Write the failing tests**

```python
from app.metering import claim_batches, run_metering_tick, send_due_batches
from app.models import MeterBatch
from tests.factories import add_calls

def test_claim_groups_calls_per_customer(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=30, cost_micros_per_min=125_000, calls=3)
    batches = claim_batches(db, now=1000)
    assert [(b.end_customer_id, b.value, b.identifier.startswith("mpb_")) for b in batches] == [(tenant.customers["bluefin"].id, 30, True)]

def test_zero_minute_calls_are_never_claimed(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=0, cost_micros_per_min=125_000, calls=1)
    assert claim_batches(db, now=1000) == []

def test_send_success(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=12, cost_micros_per_min=45_000, calls=2)
    report = run_metering_tick(db, fake_stripe, now=1000)
    assert report.sent == 1
    name, kwargs = fake_stripe.calls[-1]
    assert name == "send_meter_event" and kwargs["value"] == 12 and kwargs["stripe_customer_id"] == "cus_lantern" and kwargs["event_name"] == "voice_minutes"
    assert db.query(MeterBatch).one().status == "sent"

def test_failure_backs_off_then_dead_letters(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["lantern"], minutes=5, cost_micros_per_min=45_000, calls=1)
    claim_batches(db, now=0)
    for attempt in range(1, 9):
        fake_stripe.fail_next["send_meter_event"] = RuntimeError("boom")
        send_due_batches(db, fake_stripe, event_name="voice_minutes", now=10_000 * attempt)
    batch = db.query(MeterBatch).one()
    assert batch.status == "dead" and batch.attempts == 8

def test_claimed_unsent_batch_is_resent_with_same_identifier(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["northwind"], minutes=4, cost_micros_per_min=55_000, calls=1)
    claimed = claim_batches(db, now=100)            # worker "dies" here
    run_metering_tick(db, fake_stripe, now=200)
    sends = [k for n, k in fake_stripe.calls if n == "send_meter_event"]
    assert len(sends) == 1 and sends[0]["identifier"] == claimed[0].identifier
    assert db.query(MeterBatch).count() == 1
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_metering.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement `metering.py`, `worker.py`, `LiveStripeGateway`; move the worker out of `lifespan`; add the compose service.**
- [ ] **Step 4: Run to verify pass** — `cd backend && pytest -q` · Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend docker-compose.yml && git commit -m "feat: batched exactly-once meter delivery worker and live Stripe gateway"`

---

### Task 7: Stripe catalog bootstrap and demo seed

**Files:**
- Create: `backend/app/catalog.py`, `backend/scripts/stripe_bootstrap.py`
- Test: `backend/tests/test_catalog.py`

**Interfaces:**
- Consumes: gateway contract, `money.Tier`, `money.tiers_to_json`, models.
- Produces: `PLAN_SPECS: dict[str, PlanSpec]` with `@dataclass(frozen=True) PlanSpec(plan_key, name, lookup_key, tiers: tuple[Tier, ...])` exactly as Global Constraints; `PLATFORM_FEE_CENTS = 50_000`; `DEMO_CUSTOMERS = (("cc_bluefin","Bluefin Health","US"), ("cc_lantern","Lantern Retail","US"), ("cc_northwind","Northwind Insurance","GB"))`; `ensure_catalog(db, gateway, *, tenant_id: str, mode: Literal["shadow","enforce"] = "shadow") -> None` (meter via `ensure_meter(event_name="voice_minutes", display_name="Voice minutes")`, stores id on `MarginPolicy` (created if missing with spec defaults), ensures 3 prices, upserts both `PricingPlan` rows); `seed_demo(db, gateway, *, tenant_id: str, now: int) -> list[EndCustomer]` (raises `ValueError("Demo already seeded; run make demo-reset")` if any demo ref exists; one test clock `frozen_time=now`; customers with `payment_method="pm_card_visa"`; subscriptions `[price_platform, price_std]`; stores sub id, clock id, period); CLI `python -m scripts.stripe_bootstrap [--seed-demo] [--mode enforce]` using `LiveStripeGateway`.
- `ensure_price` spec dicts (the gateway turns them into Stripe params): platform `{"type": "licensed", "unit_amount": 50000, "interval": "month"}`; metered `{"type": "metered", "meter_event_name": "voice_minutes", "tiers": tiers_to_json(...), "interval": "month"}`.

- [ ] **Step 1: Write the failing tests**

```python
from app.catalog import ensure_catalog, seed_demo
from app.models import EndCustomer, MarginPolicy, PricingPlan
import pytest

def test_ensure_catalog_is_idempotent(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    ensure_catalog(db, fake_stripe, tenant_id="t2", mode="enforce")
    keys = [k["lookup_key"] for n, k in fake_stripe.calls if n == "ensure_price"]
    assert sorted(set(keys)) == ["mp_minutes_premium_v1", "mp_minutes_standard_v1", "mp_platform_fee_v1"]
    std = db.get(PricingPlan, ("t2", "standard"))
    assert std.tiers_json == [{"up_to": 10000, "unit_amount_cents": 12}, {"up_to": 50000, "unit_amount_cents": 10}, {"up_to": None, "unit_amount_cents": 9}]
    assert db.get(MarginPolicy, "t2").floor_bps == 2500 and db.get(MarginPolicy, "t2").enforcement_mode == "enforce"

def test_seed_demo_puts_three_customers_on_one_clock(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="t2")
    customers = seed_demo(db, fake_stripe, tenant_id="t2", now=1_796_860_800)
    assert {c.external_ref for c in customers} == {"cc_bluefin", "cc_lantern", "cc_northwind"}
    assert len({c.stripe_clock_id for c in customers}) == 1
    created = [k for n, k in fake_stripe.calls if n == "create_customer"]
    assert all(k["payment_method"] == "pm_card_visa" for k in created)
    with pytest.raises(ValueError, match="Demo already seeded"):
        seed_demo(db, fake_stripe, tenant_id="t2", now=1_796_860_800)
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_catalog.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement `catalog.py` and the CLI.**
- [ ] **Step 4: Run to verify pass** — same · Expected: PASS. Then against the sandbox: `cd backend && python -m scripts.stripe_bootstrap --seed-demo --mode enforce` · Expected: prints meter id, 3 price ids, clock id, 3 customers.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: idempotent Stripe catalog bootstrap and demo seed on a test clock"`

---

### Task 8: Margin read models and API

**Files:**
- Create: `backend/app/margin.py`, `backend/app/routers/margin.py`
- Modify: `backend/app/main.py` (include router)
- Test: `backend/tests/test_margin.py`

**Interfaces:**
- Consumes: `money.graduated_charge_cents`, `money.apply_percent_off_cents`, `money.margin_bps`, `money.tiers_from_json`, models, `deps.current_principal`.
- Produces: `@dataclass(frozen=True) CostBasis(micros_per_min: int, minutes: int, source: Literal["trailing_30d", "default"])`; `cost_basis(db, *, tenant_id: str, end_customer_id: str, now: datetime, policy: MarginPolicy) -> CostBasis`; `@dataclass MarginSnapshot(end_customer_id, external_ref, name, country, plan_key, minutes: int, revenue_cents: int, cost_micros: int, price_micros_per_min: int | None, cost_micros_per_min: int | None, margin_bps: int | None, status: Literal["healthy", "at_risk", "below_floor", "no_usage"], cost_mix_micros_per_min: dict[str, int])`; `customer_snapshot(db, *, ec: EndCustomer, policy: MarginPolicy, plan: PricingPlan) -> MarginSnapshot` (calls with `started_at >= period_start`; revenue = platform fee + tiers(minutes), reduced by the latest *applied* `forever` discount); `status_for(margin_bps: int | None, policy) -> str` (below floor `< floor_bps`; at risk `< floor_bps + at_risk_band_bps`; `None` → `no_usage`).
- HTTP: `GET /api/v1/margin/customers` → `{"customers": [MarginSnapshot…] sorted by margin ascending (no_usage last), "totals": {"minutes", "revenue_cents", "cost_micros", "margin_bps", "below_floor_count"}, "policy": {"floor_bps", "enforcement_mode"}, "period": {"start", "end"}, "latest_calls": [10 newest calls across the tenant: call_id, customer name, started_at, billable_minutes, cost_total_micros]}`; `GET /api/v1/margin/customers/{id}` → snapshot + `"basis": CostBasis` + `"min_price_micros_per_min"` + `"recent_calls"` (50, newest first) + `"deals"`; 404 for other tenants' ids.

- [ ] **Step 1: Write the failing tests**

```python
from tests.factories import add_calls

def seed_period(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=40_120, cost_micros_per_min=125_000, calls=40)
    add_calls(db, tenant.customers["lantern"], minutes=60_050, cost_micros_per_min=45_000, calls=50)
    add_calls(db, tenant.customers["northwind"], minutes=18_010, cost_micros_per_min=55_000, calls=20)

def test_margin_list_matches_spec_numbers(api, tenant, db):
    seed_period(db, tenant); api.login("finance@aurva.example")
    body = api.get("/api/v1/margin/customers").json()
    rows = {r["external_ref"]: r for r in body["customers"]}
    assert rows["cc_bluefin"]["revenue_cents"] == 471_200 and rows["cc_bluefin"]["margin_bps"] == -643
    assert rows["cc_bluefin"]["status"] == "below_floor"
    assert rows["cc_lantern"]["margin_bps"] == 5908 and rows["cc_northwind"]["margin_bps"] == 6039
    assert [r["external_ref"] for r in body["customers"]][0] == "cc_bluefin"
    assert body["totals"]["minutes"] == 118_180 and body["totals"]["below_floor_count"] == 1

def test_cost_basis_falls_back_to_default(db, tenant):
    from app.margin import cost_basis
    from app.models import MarginPolicy
    add_calls(db, tenant.customers["bluefin"], minutes=120, cost_micros_per_min=125_000, calls=2)
    basis = cost_basis(db, tenant_id="aurva", end_customer_id=tenant.customers["bluefin"].id,
                       now=datetime(2026, 12, 20, tzinfo=timezone.utc), policy=db.get(MarginPolicy, "aurva"))
    assert (basis.micros_per_min, basis.minutes, basis.source) == (60_000, 120, "default")

def test_detail_is_tenant_scoped(api, tenant):
    api.login("finance@aurva.example")
    assert api.get("/api/v1/margin/customers/not-mine").status_code == 404
```
(Import `datetime, timezone`; `add_calls` default `started_at` is `2026-12-11T00:00Z`.)

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_margin.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement `margin.py` + router.**
- [ ] **Step 4: Run to verify pass** — Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: per-customer margin snapshots and margin API"`

---

### Task 9: Policy engine (pure R1 and R2)

**Files:**
- Create: `backend/app/policy.py`
- Test: `backend/tests/test_policy.py`

**Interfaces:**
- Consumes: `money.*`, `margin.CostBasis`.
- Produces: `@dataclass(frozen=True) PlanTerms(plan_key: str, platform_fee_cents: int, tiers: tuple[Tier, ...])`; `@dataclass(frozen=True) Decision(allowed: bool, rule: Literal["R1"], cost_micros_per_min: int, min_price_micros_per_min: int, price_micros_per_min: int, margin_bps_after: int | None, volume_minutes: int, basis_source: str, explanation: str)`; `min_price_micros(cost_micros_per_min: int, floor_bps: int) -> int` (ceil); `revenue_after_cents(volume: int, plan: PlanTerms, percent_off: int) -> int`; `effective_price_micros(volume: int, plan: PlanTerms, percent_off: int = 0) -> int` (floor; volume clamped to ≥ 1); `evaluate(*, customer_name: str, basis: CostBasis, plan: PlanTerms, percent_off: int, floor_bps: int, change: Literal["discount", "plan"]) -> Decision`; `format_usd_per_min(micros: int) -> str` (`"$0.125"`, 3 decimals, half-up); `add_months(ts: int, months: int) -> int` (UTC, day clamped to month end); `next_effective_period_start(*, period_end: int, now: int, notice_days: int) -> int`; `notice_due(effective_at: int, notice_days: int) -> int`.
- Exact explanation copy: blocked — `"{name}'s calls cost {C}/min over the last 30 days. At your {floor}% floor the lowest price you can charge is {Pmin}/min. This {discount|plan} would charge {Peff}/min."`; allowed — `"Allowed. {name} would pay {Peff}/min, above your minimum of {Pmin}/min."`; when `basis.source == "default"` append `" Not enough call history for {name} ({minutes} min). Using your default cost of {C}/min."`; floor printed as integer percent (`25`).

- [ ] **Step 1: Write the failing tests**

```python
from app.margin import CostBasis
from app.money import Tier
from app.policy import PlanTerms, add_months, evaluate, next_effective_period_start, notice_due
from tests.factories import ts

STD = PlanTerms("standard", 50_000, (Tier(10_000, 12), Tier(50_000, 10), Tier(None, 9)))
PREM = PlanTerms("premium", 50_000, (Tier(10_000, 18), Tier(50_000, 16), Tier(None, 14)))

def test_lantern_30_percent_allowed():
    d = evaluate(customer_name="Lantern Retail", basis=CostBasis(45_000, 60_050, "trailing_30d"), plan=STD, percent_off=30, floor_bps=2500, change="discount")
    assert d.allowed and d.price_micros_per_min == 76_988 and d.min_price_micros_per_min == 60_000

def test_bluefin_10_percent_blocked_with_exact_copy():
    d = evaluate(customer_name="Bluefin Health", basis=CostBasis(125_000, 40_120, "trailing_30d"), plan=STD, percent_off=10, floor_bps=2500, change="discount")
    assert not d.allowed and d.price_micros_per_min == 105_702 and d.min_price_micros_per_min == 166_667
    assert d.explanation == ("Bluefin Health's calls cost $0.125/min over the last 30 days. At your 25% floor the lowest price "
                             "you can charge is $0.167/min. This discount would charge $0.106/min.")

def test_bluefin_premium_allowed():
    d = evaluate(customer_name="Bluefin Health", basis=CostBasis(125_000, 40_120, "trailing_30d"), plan=PREM, percent_off=0, floor_bps=2500, change="plan")
    assert d.allowed and d.price_micros_per_min == 177_447 and d.margin_bps_after == 2956

def test_boundary_equal_is_allowed_one_below_is_blocked():
    plan = PlanTerms("flat", 0, (Tier(None, 8),))                      # 80,000 micros/min
    assert evaluate(customer_name="X", basis=CostBasis(60_000, 1000, "trailing_30d"), plan=plan, percent_off=0, floor_bps=2500, change="plan").allowed
    assert not evaluate(customer_name="X", basis=CostBasis(60_001, 1000, "trailing_30d"), plan=plan, percent_off=0, floor_bps=2500, change="plan").allowed

def test_full_discount_is_blocked_and_default_note_added():
    d = evaluate(customer_name="Harbor Telecare", basis=CostBasis(60_000, 120, "default"), plan=STD, percent_off=100, floor_bps=2500, change="discount")
    assert not d.allowed and d.explanation.endswith("Not enough call history for Harbor Telecare (120 min). Using your default cost of $0.060/min.")

def test_r2_dates():
    assert next_effective_period_start(period_end=ts("2027-01-10"), now=ts("2026-12-10"), notice_days=14) == ts("2027-01-10")
    assert notice_due(ts("2027-01-10"), 14) == ts("2026-12-27")
    assert next_effective_period_start(period_end=ts("2027-01-10"), now=ts("2026-12-30"), notice_days=14) == ts("2027-02-10")
    assert add_months(ts("2027-01-31"), 1) == ts("2027-02-28")
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_policy.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement `policy.py`** (no DB, no Stripe imports).
- [ ] **Step 4: Run to verify pass** — Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend/app/policy.py backend/tests/test_policy.py && git commit -m "feat: pure margin-floor and notice-period policy engine"`

---

### Task 10: Deal Desk service and API (R1–R3)

**Files:**
- Create: `backend/app/deals.py`, `backend/app/routers/deals.py`
- Modify: `backend/app/main.py` (include router)
- Test: `backend/tests/test_deals.py`

**Interfaces:**
- Consumes: `policy.*`, `margin.cost_basis`, `deps.Principal`, `deps.require_session`, `deps.require_finance_admin`, `audit.record_audit`, gateway.
- Produces: `evaluate_request(db, *, tenant_id: str, end_customer_id: str, kind: Literal["discount", "reprice"], percent_off: int | None, plan_key: str | None, now: datetime) -> Decision`; `submit_request(db, gateway, *, principal: Principal, end_customer_id: str, kind, percent_off: int | None, duration: Literal["once", "forever"] | None, plan_key: str | None, requester_kind: Literal["user", "api", "agent"]) -> DealRequest`; `request_override(db, *, principal, deal_id: str) -> DealRequest`; `approve_override(db, gateway, *, principal, deal_id: str, reason: str) -> DealRequest`.
- Behaviour: enforce + allowed → apply → `applied`; enforce + blocked → `blocked`, **no gateway call**; shadow + blocked → apply → `would_block`; discount → `create_coupon(percent_off, duration, name=f"{pct}% off — {customer}", idempotency_key=deal.id)` + `apply_coupon`; reprice → `now = gateway.customer_now(stripe_customer_id)`, `effective_at = next_effective_period_start(period_end=ec.period_end, now=now, notice_days)`, `schedule_plan_change(new_price_ids=[platform, new metered], effective_at, idempotency_key=deal.id)`, stores `effective_at`, `notice_due_at`; gateway exception → `failed` + audit, re-raised as HTTP 502; override approval requires finance admin, approver ≠ `requested_by`, reason ≥ 10 chars, only for `discount` in `override_pending`; creates coupon with `duration="once"` → `overridden`. Audit actions: `deal.applied`, `deal.blocked`, `deal.would_block`, `deal.override_requested`, `deal.overridden`, `deal.failed`.
- HTTP: `POST /api/v1/deals/evaluate` (no writes) · `POST /api/v1/deals` · `GET /api/v1/deals` → `{"items": [...], "pending": [...]}` · `POST /api/v1/deals/{id}/override-request` · `POST /api/v1/deals/{id}/approve` `{reason}`. Validation: discount needs `percent_off` 1–100 and `duration`; reprice needs a known `plan_key` different from the current one → else 422.

- [ ] **Step 1: Write the failing tests**

```python
from app.models import DealRequest
from tests.factories import add_calls, ts

def seed(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=40_120, cost_micros_per_min=125_000, calls=40)
    add_calls(db, tenant.customers["lantern"], minutes=60_050, cost_micros_per_min=45_000, calls=50)

def discount(api, ec, pct, duration="forever"):
    return api.post("/api/v1/deals", json={"end_customer_id": ec.id, "kind": "discount", "percent_off": pct, "duration": duration})

def test_blocked_discount_never_reaches_stripe(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("sales@aurva.example")
    body = discount(api, tenant.customers["bluefin"], 10).json()
    assert body["status"] == "blocked" and body["decision"]["min_price_micros_per_min"] == 166_667
    assert not [n for n, _ in fake_stripe.calls if n in ("create_coupon", "apply_coupon")]

def test_allowed_discount_is_applied_idempotently(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("sales@aurva.example")
    body = discount(api, tenant.customers["lantern"], 30).json()
    coupon = [k for n, k in fake_stripe.calls if n == "create_coupon"][0]
    assert body["status"] == "applied" and coupon["idempotency_key"] == body["id"] and coupon["percent_off"] == 30

def test_shadow_mode_applies_but_records_would_block(api, tenant, db, fake_stripe):
    from app.models import MarginPolicy
    seed(db, tenant); db.get(MarginPolicy, "aurva").enforcement_mode = "shadow"; db.commit()
    api.login("sales@aurva.example")
    assert discount(api, tenant.customers["bluefin"], 10).json()["status"] == "would_block"
    assert any(n == "apply_coupon" for n, _ in fake_stripe.calls)

def test_reprice_uses_customer_clock_time(api, tenant, db, fake_stripe):
    seed(db, tenant); fake_stripe.now = ts("2026-12-10"); api.login("finance@aurva.example")
    body = api.post("/api/v1/deals", json={"end_customer_id": tenant.customers["bluefin"].id, "kind": "reprice", "plan_key": "premium"}).json()
    assert body["status"] == "applied" and body["effective_at"] == ts("2027-01-10") and body["notice_due_at"] == ts("2026-12-27")

def test_override_rules(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("finance@aurva.example")
    deal = discount(api, tenant.customers["bluefin"], 10).json()
    api.post(f"/api/v1/deals/{deal['id']}/override-request")
    assert api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"}).status_code == 403  # same person
    api.login("sales@aurva.example")
    assert api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"}).status_code == 403  # not finance admin

def test_evaluate_writes_nothing(api, tenant, db):
    seed(db, tenant); api.login("sales@aurva.example")
    r = api.post("/api/v1/deals/evaluate", json={"end_customer_id": tenant.customers["bluefin"].id, "kind": "discount", "percent_off": 10})
    assert r.json()["allowed"] is False and db.query(DealRequest).count() == 0

def test_invalid_percent_rejected(api, tenant):
    api.login("sales@aurva.example")
    assert discount(api, tenant.customers["lantern"], 0).status_code == 422
    assert discount(api, tenant.customers["lantern"], 101).status_code == 422
```
Add one test where a second finance admin (create `finance2@aurva.example` in the test) approves with reason `"Strategic renewal"` → status `overridden` and the coupon call has `duration == "once"`; and one where reason `"too short"` → 422.

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_deals.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement `deals.py` + router.**
- [ ] **Step 4: Run to verify pass** — `cd backend && pytest -q` · Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: deal desk with margin floor, notice period and two-person override"`

---

### Task 11: Invoice verification engine (R4)

**Files:**
- Create: `backend/app/verification.py`
- Test: `backend/tests/test_verification.py`

**Interfaces:**
- Consumes: gateway (`get_invoice`, `hold_invoice`, `add_invoice_item`, `finalize_and_pay`), `money.graduated_charge_cents`, `money.margin_bps`, `audit.record_audit`, models.
- Produces: `on_invoice_created(db, gateway, *, invoice_id: str, now: int) -> InvoiceVerification | None` (unmanaged customer → `None`; existing row → returned unchanged; `billing_reason != "subscription_cycle"` → `not_checked`; enforce → `hold_invoice` **before** inserting the row; then `verify_invoice`); `verify_invoice(db, gateway, *, invoice_id: str, now: int) -> InvoiceVerification`; `apply_correction(db, gateway, *, principal: Principal, invoice_id: str, now: int) -> InvoiceVerification`; `release_invoice(db, gateway, *, principal, invoice_id: str, reason: str) -> InvoiceVerification`; `recheck_waiting(db, gateway, *, now: int) -> int`; `mark_paid(db, *, invoice_id: str, card_last4: str | None) -> None`; `mark_payment_failed(db, *, invoice_id: str) -> None`.
- Algorithm (spec §5 R4): usage line = line whose `price_id` is one of the tenant's `PricingPlan.stripe_metered_price_id`; window `[line.period_start, line.period_end)`; pending = batches of this end customer in window with `status != "sent"` → `waiting` (or `held` with `diff_json={"reason": "usage still not delivered"}` once `now - first_seen_at > verification_max_wait_seconds`); `ledger_qty` = Σ sent batch values in window; `expected = graduated_charge_cents(ledger_qty, plan tiers)`; corrections = Σ `amount_cents` of lines with `metadata["marginpulse_verification"] == invoice_id`; verified iff spec rule 4; enforce + verified → `finalize_and_pay` → `paid` (if returned status is `paid`) else `verified`; mismatch → `held` with `diff_json = {"stripe_quantity", "ledger_quantity", "delta_minutes", "delta_cents"}`; shadow → `shadow_match`/`shadow_mismatch`, no Stripe writes. Correction description: `"Correction: {n} unverified minutes removed (MarginPulse)"` when Stripe > ledger, `"Correction: {n} unbilled minutes added (MarginPulse)"` otherwise; amount `expected - stripe_amount`. Stores `realized_margin_bps = margin_bps(total_cents, ledger_cost_micros)` where ledger cost = Σ `cost_total_micros` of calls in the window's batches. Audit: `invoice.held`, `invoice.verified`, `invoice.corrected`, `invoice.released`, `invoice.paid`, `invoice.payment_failed`, `invoice.waiting`, `invoice.not_checked`.
- Uses the `FakeStripeGateway` helpers from Task 3 (`add_draft_invoice`, line-appending `add_invoice_item`, `finalize_and_pay` → `paid` / `4242`). `mark_paid` stores `card_last4`.

- [ ] **Step 1: Write the failing tests**

```python
from app.models import InvoiceVerification
from app.verification import apply_correction, on_invoice_created, recheck_waiting
from tests.factories import add_calls, ts

P0, P1 = ts("2026-12-10"), ts("2027-01-10")

def sent(db, tenant, name, minutes):
    add_calls(db, tenant.customers[name], minutes=minutes, cost_micros_per_min=125_000, calls=10, batch_status="sent", meter_timestamp=P0 + 3600)

def test_match_is_finalized_and_paid(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    names = [n for n, _ in fake_stripe.calls]
    assert v.status == "paid" and names.index("hold_invoice") < names.index("finalize_and_pay")

def test_mismatch_is_held_with_diff_then_corrected(db, tenant, fake_stripe, finance_principal):
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_140, 421_400, P0, P1)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"stripe_quantity": 40_140, "ledger_quantity": 40_120, "delta_minutes": 20, "delta_cents": 200}
    assert not any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)
    v = apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    item = [k for n, k in fake_stripe.calls if n == "add_invoice_item"][0]
    assert item["amount_cents"] == -200 and item["description"] == "Correction: 20 unverified minutes removed (MarginPulse)"
    assert v.status == "paid"

def test_pending_usage_waits_then_holds(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["northwind"], minutes=100, cost_micros_per_min=55_000, calls=1, batch_status="pending", meter_timestamp=P0 + 60)
    fake_stripe.add_draft_invoice("in_n", "cus_northwind", 100, 1_200, P0, P1)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_n", now=P1 + 600).status == "waiting"
    recheck_waiting(db, fake_stripe, now=P1 + 600 + 3001)
    v = db.get(InvoiceVerification, "in_n")
    assert v.status == "held" and v.diff_json == {"reason": "usage still not delivered"}

def test_on_invoice_created_is_idempotent(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 601)
    assert [n for n, _ in fake_stripe.calls].count("hold_invoice") == 1
    assert [n for n, _ in fake_stripe.calls].count("finalize_and_pay") == 1

def test_shadow_mode_never_touches_invoice(db, tenant, fake_stripe):
    from app.models import MarginPolicy
    db.get(MarginPolicy, "aurva").enforcement_mode = "shadow"; db.commit()
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_140, 421_400, P0, P1)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1).status == "shadow_mismatch"
    assert not [n for n, _ in fake_stripe.calls if n in ("hold_invoice", "add_invoice_item", "finalize_and_pay")]

def test_non_cycle_invoice_not_checked(db, tenant, fake_stripe):
    fake_stripe.add_draft_invoice("in_c", "cus_lantern", 0, 0, P0, P1, billing_reason="subscription_create")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_c", now=P0).status == "not_checked"
```
Add fixture `finance_principal` in `conftest.py`: `Principal("aurva", "user", "finance@aurva.example", "finance_admin")`. Add a release test: release with reason `"Customer approved overage"` → `released` then `paid`; reason `""` → `ValueError`.

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_verification.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement `verification.py`.**
- [ ] **Step 4: Run to verify pass** — Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: fail-closed invoice verification with hold, correction and release"`

---

### Task 12: Webhook dispatcher, invoice API, worker recheck

**Files:**
- Create: `backend/app/webhooks.py`, `backend/app/routers/invoices.py`, `backend/app/routers/audit.py`
- Modify: `backend/app/main.py` (webhook route: keep signature check + `BillingEvent` dedupe, then call `handle_event`; move the legacy tenant-billing branch into `webhooks.py`; include routers), `backend/app/worker.py` (call `recheck_waiting` every `verification_recheck_seconds`)
- Test: `backend/tests/test_webhooks.py`

**Interfaces:**
- Consumes: `verification.*`, models, gateway.
- Produces: `handle_event(db, gateway, event: dict, *, now: int) -> str` returning an outcome tag (`"verification"`, `"paid"`, `"onboarded"`, `"subscription"`, `"ignored"`); handlers: `invoice.created` → `on_invoice_created` (None → `"ignored"`); `invoice.paid` → `mark_paid` (last4 from `get_invoice`); `invoice.payment_failed` → `mark_payment_failed`; `checkout.session.completed` → upsert `EndCustomer` from session `metadata` (`tenant_id`, `external_ref`, `name`, `country`) + `get_subscription(session.subscription)` (period, plan from price ids), audit `customer.onboarded` — idempotent on `external_ref`; `customer.subscription.updated|deleted` → update `EndCustomer.period_start/period_end` from **items** (Basil) and legacy `TenantBilling` using the same item-level period.
- HTTP: `GET /api/v1/invoices` → `{"items": [verification + customer name], "held_count"}`; `POST /api/v1/invoices/{id}/recheck`; `POST /api/v1/invoices/{id}/correct` (finance admin); `POST /api/v1/invoices/{id}/release` `{reason}` (finance admin); `GET /api/v1/audit?kind=decisions|invoices|calls|settings&limit=100` (kinds map to action prefixes: decisions → `deal.`; invoices → `invoice.`; calls → `calls.`, `meter.`, `demo.`; settings → `policy.`, `checkout.`, `customer.`); `GET /api/v1/audit/verify` → `{"calls": ChainReport, "audit": ChainReport}`.

- [ ] **Step 1: Write the failing tests**

```python
from app.webhooks import handle_event
from tests.factories import ts

def test_invoice_created_for_unknown_customer_is_ignored(db, tenant, fake_stripe):
    fake_stripe.add_draft_invoice("in_x", "cus_stranger", 10, 120, ts("2026-12-10"), ts("2027-01-10"))
    assert handle_event(db, fake_stripe, {"type": "invoice.created", "data": {"object": {"id": "in_x", "customer": "cus_stranger"}}}, now=0) == "ignored"
    assert not any(n == "hold_invoice" for n, _ in fake_stripe.calls)

def test_checkout_completed_onboards_once(db, tenant, fake_stripe):
    fake_stripe.add_subscription("sub_h", "cus_harbor", ["price_platform", "price_std"], ts("2026-12-12"), ts("2027-01-12"))
    event = {"type": "checkout.session.completed", "data": {"object": {"customer": "cus_harbor", "subscription": "sub_h",
             "metadata": {"tenant_id": "aurva", "external_ref": "cc_harbor", "name": "Harbor Telecare", "country": "GB"}}}}
    assert handle_event(db, fake_stripe, event, now=0) == "onboarded"
    handle_event(db, fake_stripe, event, now=1)
    from app.models import EndCustomer
    rows = db.query(EndCustomer).filter_by(external_ref="cc_harbor").all()
    assert len(rows) == 1 and rows[0].plan_key == "standard" and rows[0].period_end == ts("2027-01-12")

def test_subscription_period_read_from_items(db, tenant, fake_stripe):
    event = {"type": "customer.subscription.updated", "data": {"object": {"id": "sub_bluefin", "customer": "cus_bluefin", "status": "active",
             "items": {"data": [{"current_period_start": ts("2027-01-10"), "current_period_end": ts("2027-02-10"), "price": {"id": "price_std"}}]}}}}
    handle_event(db, fake_stripe, event, now=0)
    assert tenant.customers["bluefin"].period_end == ts("2027-02-10")

def test_invoice_routes_role_gated(api, tenant):
    api.login("sales@aurva.example")
    assert api.post("/api/v1/invoices/in_b/correct").status_code == 403
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_webhooks.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement dispatcher, routers, worker recheck; keep every legacy webhook test in `test_api.py` passing.**
- [ ] **Step 4: Run all backend tests** — `cd backend && pytest -q` · Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: Stripe webhook dispatcher, invoice and audit APIs"`

---

### Task 13: Setup API — status, mode, Checkout onboarding, Stripe sync

**Files:**
- Create: `backend/app/routers/setup.py`
- Modify: `backend/app/main.py` (include router)
- Test: `backend/tests/test_setup.py`

**Interfaces:**
- Consumes: gateway (`account_summary`, `create_checkout_session`, `list_managed_subscriptions`), models, `audit.record_audit`, `deps`.
- Produces: `GET /api/v1/setup/status` → `{"checks": [{"key": "stripe"|"meter"|"plans"|"first_call"|"webhooks"|"meter_delivery", "ok": bool, "detail": str}], "mode": "shadow"|"enforce", "time_to_first_call_seconds": int | null, "policy": {...}}` (details exactly: `"Test mode · {account}"`, `"Meter voice_minutes not found — run make stripe-bootstrap"`, `"First call received {n}s ago"` / `"Waiting for your first call…"`, `"{n} meter batches failed — check Stripe key"`); `PUT /api/v1/setup/mode` `{mode}` (finance admin, audit `policy.mode_changed`); `POST /api/v1/setup/checkout-link` `{name, country, external_ref}` → `{"url"}` with metadata `{tenant_id, external_ref, name, country}`, success URL `{dashboard_origin}/dashboard?checkout=success`, audit `checkout.link_created`; `POST /api/v1/setup/sync-stripe` (finance admin) → `{"imported": n}` creating `EndCustomer` rows for subscriptions on managed prices not yet known (`external_ref = stripe customer id`).

- [ ] **Step 1: Write the failing tests**

```python
def test_status_reports_waiting_for_first_call(api, tenant):
    api.login("finance@aurva.example")
    checks = {c["key"]: c for c in api.get("/api/v1/setup/status").json()["checks"]}
    assert checks["first_call"] == {"key": "first_call", "ok": False, "detail": "Waiting for your first call…"}

def test_mode_change_is_finance_only_and_audited(api, tenant, db):
    api.login("sales@aurva.example")
    assert api.put("/api/v1/setup/mode", json={"mode": "shadow"}).status_code == 403
    api.login("finance@aurva.example")
    assert api.put("/api/v1/setup/mode", json={"mode": "shadow"}).json()["mode"] == "shadow"
    from app.models import AuditEvent
    assert db.query(AuditEvent).filter_by(action="policy.mode_changed").count() == 1

def test_checkout_link_carries_metadata(api, tenant, fake_stripe):
    api.login("sales@aurva.example")
    url = api.post("/api/v1/setup/checkout-link", json={"name": "Harbor Telecare", "country": "GB", "external_ref": "cc_harbor"}).json()["url"]
    kwargs = [k for n, k in fake_stripe.calls if n == "create_checkout_session"][0]
    assert url.startswith("https://") and kwargs["metadata"] == {"tenant_id": "aurva", "external_ref": "cc_harbor", "name": "Harbor Telecare", "country": "GB"}
    assert kwargs["price_ids"] == ["price_platform", "price_std"] and kwargs["metered_price_ids"] == ["price_std"]
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_setup.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement the router.**
- [ ] **Step 4: Run to verify pass** — Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: setup status, enforcement mode, Checkout onboarding links"`

---

### Task 14: Demo console backend

**Files:**
- Create: `backend/app/demo.py`, `backend/app/routers/demo.py`
- Modify: `backend/app/main.py` (include router)
- Test: `backend/tests/test_demo.py`

**Interfaces:**
- Consumes: `calls.ingest_calls`, gateway (`meter_event_total`, `send_meter_event`, `advance_clock`), models, `audit.record_audit`.
- Produces: `DEMO_PROFILES: dict[str, Profile]` with `@dataclass(frozen=True) Profile(external_ref: str, target_minutes: int, avg_call_minutes: int, cost_micros_per_min: dict[str, int])` = bluefin `40_120`, 11, `{stt: 10_000, llm: 55_000, tts: 45_000, telephony: 15_000}`; lantern `60_050`, 3, `{7_000, 12_000, 15_000, 11_000}`; northwind `18_010`, 5, `{8_000, 20_000, 15_000, 12_000}`; `generate_calls(profile: Profile, *, seed: int, start: datetime) -> list[dict]` (deterministic `random.Random(seed)`; durations vary ±40% around the average; the last call is sized so billable minutes sum **exactly** to `target_minutes`; each component cost = billable minutes × per-minute micros, emitted as a USD string); `simulate_month(db_factory, *, tenant_id: str, seed: int = 42, duration_seconds: float = 15.0, progress: DemoProgress) -> None` (ingests interleaved chunks of 500 via `ingest_calls`, sleeping to spread over `duration_seconds`); `stripe_sync(db, gateway, *, tenant_id: str, now: int) -> list[dict]` (`{"external_ref", "ledger_minutes", "stripe_minutes", "ok"}` using `meter_event_total(start=period_start, end=now + 300)`); `inject_duplicate(db, gateway, *, tenant_id: str, end_customer_id: str, minutes: int = 20) -> str` (sends directly with identifier `mp-inject-{uuid}`; audit `demo.injected_duplicate`); `advance_clock(db, gateway, *, tenant_id: str) -> int` (target = max `period_end` of clock customers + 600).
- HTTP (guarded by dependency `require_demo_console` → 404 unless `APP_ENV=development` and `DEMO_CONSOLE=true`; finance admin session): `POST /api/v1/demo/simulate` → starts a background thread, `409` if already running; `GET /api/v1/demo/progress` → `{"running", "calls_done", "calls_total"}`; `GET /api/v1/demo/stripe-sync`; `POST /api/v1/demo/inject-duplicate` `{end_customer_id, minutes}`; `POST /api/v1/demo/advance-clock` → `{"advanced_to"}`.

- [ ] **Step 1: Write the failing tests**

```python
from datetime import datetime, timezone
from app.demo import DEMO_PROFILES, generate_calls

START = datetime(2026, 12, 10, tzinfo=timezone.utc)

def test_generated_minutes_hit_target_exactly_and_costs_match():
    from app.money import billable_minutes, parse_usd_to_micros
    calls = generate_calls(DEMO_PROFILES["cc_bluefin"], seed=42, start=START)
    minutes = sum(billable_minutes(c["duration_seconds"]) for c in calls)
    llm = sum(parse_usd_to_micros(c["costs"]["llm"]) for c in calls)
    assert minutes == 40_120 and llm == 40_120 * 55_000

def test_generation_is_deterministic():
    a = generate_calls(DEMO_PROFILES["cc_lantern"], seed=42, start=START)
    assert a == generate_calls(DEMO_PROFILES["cc_lantern"], seed=42, start=START)

def test_demo_routes_hidden_unless_enabled(api, tenant, monkeypatch):
    monkeypatch.setattr("app.config.settings.demo_console", False)
    api.login("finance@aurva.example")
    assert api.post("/api/v1/demo/advance-clock").status_code == 404

def test_inject_duplicate_bypasses_ledger(api, tenant, fake_stripe, monkeypatch, db):
    monkeypatch.setattr("app.config.settings.demo_console", True)
    api.login("finance@aurva.example")
    api.post("/api/v1/demo/inject-duplicate", json={"end_customer_id": tenant.customers["bluefin"].id, "minutes": 20})
    sent = [k for n, k in fake_stripe.calls if n == "send_meter_event"][0]
    assert sent["value"] == 20 and sent["identifier"].startswith("mp-inject-")
    from app.models import Call
    assert db.query(Call).count() == 0
```

- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_demo.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement `demo.py` + router.**
- [ ] **Step 4: Run to verify pass** — `cd backend && pytest -q` · Expected: PASS.
- [ ] **Step 5: Commit** — `git add backend && git commit -m "feat: demo console backend: simulator, Stripe sync check, duplicate injection, clock advance"`

---

### Task 15: SDKs (Python and Node) — easy integration

**Files:**
- Create: `sdk/python/marginpulse.py`, `sdk/python/test_marginpulse.py`, `sdk/node/marginpulse.mjs`, `sdk/node/marginpulse.d.ts`, `sdk/node/marginpulse.test.mjs`, `sdk/README.md`

**Interfaces:**
- Produces (Python, stdlib only — `urllib.request`, `json`, `time`): `class MarginPulse: __init__(self, api_key: str, base_url: str = "http://localhost:8000", timeout: float = 10.0, max_retries: int = 3)`; `record_calls(self, calls: list[dict]) -> list[dict]` (splits into 500-record chunks, POSTs to `/api/v1/calls`, retries 429/5xx/URLError with sleeps 0.5, 1, 2 s, raises `MarginPulseError(status, message)` on other errors, returns concatenated `results`).
- Produces (Node, zero deps, ESM): `export class MarginPulse { constructor({ apiKey, baseUrl = "http://localhost:8000", maxRetries = 3, fetch = globalThis.fetch }); async recordCalls(calls) }` with identical behaviour; `export class MarginPulseError extends Error { status }`; `.d.ts` types `CallRecord`, `CallResult`.
- `sdk/README.md`: 3 snippets (cURL, Python, Node) identical to UX spec S6; explains idempotency by `call_id` and shadow → enforce.

- [ ] **Step 1: Write the failing tests** — Python: start `http.server` on a free port in a thread whose handler returns 503 once then `{"results": [...]}`; assert `record_calls([...1001 records...])` made 4 requests (3 chunks + 1 retry) and returned 1001 results. Node (`node --test`): inject a fake `fetch` returning 503 then 200; assert two calls and that the body of each request has ≤ 500 calls.
- [ ] **Step 2: Run to verify failure** — `python3 -m pytest sdk/python -q` and `node --test sdk/node` · Expected: FAIL.
- [ ] **Step 3: Implement both SDKs + README.**
- [ ] **Step 4: Run to verify pass** — same commands · Expected: PASS.
- [ ] **Step 5: Commit** — `git add sdk && git commit -m "feat: zero-dependency Python and Node SDKs for call ingestion"`

---

### Task 16: MCP tools for AI agents (propose, never approve)

**Files:**
- Modify: `mcp-server/server.py`
- Test: `backend/tests/test_mcp.py` (extend)

**Interfaces:**
- Consumes: `margin.customer_snapshot`, `deals.evaluate_request`, `deals.submit_request`, existing `_tenant(api_key)`.
- Produces MCP tools: `get_margin(customer_ref: str, api_key: str | None = None) -> dict` (snapshot + basis); `propose_discount(customer_ref: str, percent_off: int, duration: str = "once", api_key: str | None = None) -> dict` (→ `submit_request(..., requester_kind="agent")`, returns `{"status", "explanation", "deal_id"}`); `propose_reprice(customer_ref: str, plan_key: str, api_key: str | None = None) -> dict`. No approve tool exists.

- [ ] **Step 1: Write the failing test** — call `propose_discount("cc_bluefin", 10)` against the seeded test DB (patch `SessionLocal` and gateway as existing MCP tests do) → `status == "blocked"`, and the stored `DealRequest.requester_kind == "agent"`; assert the module exposes no attribute named `approve_override`.
- [ ] **Step 2: Run to verify failure** — `cd backend && pytest tests/test_mcp.py -v` · Expected: FAIL.
- [ ] **Step 3: Implement the tools.**
- [ ] **Step 4: Run to verify pass** — Expected: PASS.
- [ ] **Step 5: Commit** — `git add mcp-server backend/tests/test_mcp.py && git commit -m "feat: MCP deal-desk tools; agents can propose but never approve"`

---

### Task 17: Frontend foundation — tokens, shell, API client, core components

**Files:**
- Create: `frontend/src/lib/api.ts`, `frontend/src/lib/types.ts`, `frontend/src/lib/format.ts`, `frontend/src/lib/usePoll.ts`, `frontend/src/components/{AppShell,Logomark,Icon,StatusPill,MetricTile,MarginBar,CostMixBar,MathCard,VerdictCard,Drawer,Stepper,Toast,SegmentedControl,CodeTabs,EmptyState}.tsx`, `frontend/src/app/dashboard/layout.tsx`, `frontend/src/components/__tests__/components.test.tsx`, `frontend/src/lib/__tests__/format.test.ts`
- Move: `frontend/src/app/dashboard/page.tsx` → `frontend/src/app/dashboard/import/page.tsx` (remove its own sidebar/topbar/login branches; keep upload, analysis, pricing simulation, API keys) and its test → `frontend/src/app/dashboard/import/__tests__/import.test.tsx` (render without the login step)
- Modify: `frontend/src/app/globals.css` (add UX spec §6.1 tokens and component classes; keep legacy classes used by the import page; raise legacy font sizes to ≥ 12px)

**Interfaces:**
- Produces: `api<T>(path: string, init?: RequestInit): Promise<T>` (prefix `/api/v1`, `credentials: "include"`, JSON; throws `ApiError { status: number; code: string; message: string; requestId?: string }` from the error envelope); typed helpers named after each endpoint in spec §9 (`getMarginCustomers`, `getMarginCustomer`, `evaluateDeal`, `submitDeal`, `listDeals`, `requestOverride`, `approveOverride`, `listInvoices`, `recheckInvoice`, `correctInvoice`, `releaseInvoice`, `listAudit`, `verifyAudit`, `getSetupStatus`, `setMode`, `createCheckoutLink`, `syncStripe`, `demoSimulate`, `demoProgress`, `demoStripeSync`, `demoInjectDuplicate`, `demoAdvanceClock`, `me`, `login`, `logout`); `usePoll<T>(fn: () => Promise<T>, intervalMs = 3000): { data?: T; error?: ApiError; loading: boolean; updatedAt?: number; refresh(): void }` (pauses when `document.hidden`); `format.ts`: `usd(cents: number): string` (`"$4,712.00"`), `usdPerMin(micros: number): string` (`"$0.125"`), `pct(bps: number | null): string` (`"−6.4%"` with U+2212, `"—"` for null), `int(n: number): string` (`"40,120"`); `StatusPill({ status })` for every status in UX spec §6.2 with exact labels and an icon; `MarginBar({ marginBps, floorBps })` with `role="img"` and `aria-label="Margin −6.4%, floor 25%"`; `CostMixBar({ mix })` legend `STT · LLM · TTS · Telephony` using `--series-1..4`; `AppShell` sidebar order Margin Pulse, Deal Desk, Invoices, Audit, Setup, Quick check (CSV), with held/below-floor badges, mode chip, role chip, Demo button (only when `/demo/progress` returns 200); `layout.tsx` shows the S0 login when `me()` fails.

- [ ] **Step 1: Write the failing tests**

```tsx
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatusPill } from "../StatusPill";
import { MarginBar } from "../MarginBar";
import { pct, usd, usdPerMin } from "../../lib/format";

describe("format", () => {
  it("formats money and margins", () => {
    expect(usd(471200)).toBe("$4,712.00");
    expect(usdPerMin(166667)).toBe("$0.167");
    expect(pct(-643)).toBe("−6.4%");
    expect(pct(null)).toBe("—");
  });
});

describe("StatusPill", () => {
  it.each([["below_floor", "Below floor"], ["held", "Held"], ["waiting", "Waiting for usage"], ["shadow_mismatch", "Shadow: mismatch"]])(
    "%s shows its label with an icon", (status, label) => {
      render(<StatusPill status={status as never} />);
      const pill = screen.getByText(label).closest("[data-status]")!;
      expect(pill.querySelector("svg")).not.toBeNull();
    });
});

describe("MarginBar", () => {
  it("has a text equivalent", () => {
    render(<MarginBar marginBps={-643} floorBps={2500} />);
    expect(screen.getByRole("img", { name: "Margin −6.4%, floor 25%" })).toBeTruthy();
  });
});
```
(`format.test.ts` holds the first block; `components.test.tsx` the rest.)

- [ ] **Step 2: Run to verify failure** — `cd frontend && npm test` · Expected: FAIL (modules missing).
- [ ] **Step 3: Implement lib, components, layout, CSS tokens; move the CSV page; match `docs/design/prototype.html` visually.**
- [ ] **Step 4: Run to verify pass** — `cd frontend && npm test && npm run build` · Expected: tests PASS, build succeeds.
- [ ] **Step 5: Commit** — `git add frontend && git commit -m "feat: dashboard shell, design tokens, API client and core components"`

---

### Task 18: Margin Pulse and Customer detail screens

**Files:**
- Create: `frontend/src/app/dashboard/page.tsx` (S1), `frontend/src/app/dashboard/customers/[id]/page.tsx` (S2), `frontend/src/app/dashboard/__tests__/pulse.test.tsx`

**Interfaces:**
- Consumes: `getMarginCustomers`, `getMarginCustomer`, `usePoll`, components from Task 17.
- Produces: S1 per UX spec (hero band, below-floor alert strip with **Review →** linking to `/dashboard/customers/{id}`, 4 metric tiles, worst-first sortable table with `aria-sort`, cost-mix panel, latest-calls list, empty state with **Open setup**, skeletons, "Paused — retrying in 5s" on error, one `aria-live="polite"` region announcing only floor crossings); S2 with MathCard, cost table, recent calls, deal history, **Request discount** / **Change plan** linking to `/dashboard/deals?customer={id}&kind=discount|reprice`.

- [ ] **Step 1: Write the failing tests** — mock `fetch` for `/margin/customers` returning the spec §3 rows; assert the first data row contains "Bluefin Health" and "Below floor"; assert the alert text `"Bluefin Health is below your 25% floor (−6.4%)."` and a link named "Review"; with `customers: []` assert text `"No calls yet."` and a link named "Open setup"; when fetch rejects, assert `"Paused — retrying in 5s"`.
- [ ] **Step 2: Run to verify failure** — `cd frontend && npm test -- pulse` · Expected: FAIL.
- [ ] **Step 3: Implement both pages.**
- [ ] **Step 4: Run to verify pass** — `cd frontend && npm test` · Expected: PASS.
- [ ] **Step 5: Commit** — `git add frontend && git commit -m "feat: Margin Pulse overview and customer detail screens"`

---

### Task 19: Deal Desk screen

**Files:**
- Create: `frontend/src/app/dashboard/deals/page.tsx`, `frontend/src/app/dashboard/deals/__tests__/deals.test.tsx`

**Interfaces:**
- Consumes: `evaluateDeal`, `submitDeal`, `listDeals`, `requestOverride`, `approveOverride`, `me`, VerdictCard, MathCard, SegmentedControl, Toast.
- Produces: S3 per UX spec: live verdict (debounced 300 ms) via `evaluateDeal`; submit label **Apply discount** / **Schedule change** / **Request override** mirroring the verdict; pending approvals list; **Approve once** dialog with reason counter (≥ 10 chars) disabled for the requester and for non-finance roles with tooltip text `"Another finance admin must approve this."` / `"Only finance admins can approve overrides."`; history table; agent requests show an "AI agent" chip; prefill from `?customer=&kind=`.

- [ ] **Step 1: Write the failing tests** — with fake timers: typing `10` for Bluefin then advancing 300 ms calls `/deals/evaluate` once and shows heading `"Blocked by margin floor"` and the exact blocked sentence; the submit button reads "Request override"; as `sales@` the **Approve once** button is disabled with the finance-only tooltip; for Lantern `30` the button reads "Apply discount" and submitting shows a toast containing `"Coupon applied"`.
- [ ] **Step 2: Run to verify failure** — `cd frontend && npm test -- deals` · Expected: FAIL.
- [ ] **Step 3: Implement the page.**
- [ ] **Step 4: Run to verify pass** — Expected: PASS.
- [ ] **Step 5: Commit** — `git add frontend && git commit -m "feat: Deal Desk with live verdicts and two-person overrides"`

---

### Task 20: Invoices and Audit screens

**Files:**
- Create: `frontend/src/app/dashboard/invoices/page.tsx`, `frontend/src/app/dashboard/audit/page.tsx`, `frontend/src/app/dashboard/invoices/__tests__/invoices.test.tsx`

**Interfaces:**
- Consumes: `listInvoices`, `correctInvoice`, `releaseInvoice`, `recheckInvoice`, `listAudit`, `verifyAudit`, Drawer, Stepper, StatusPill.
- Produces: S4 (hold banner `"1 invoice held — nothing is charged until it matches your call ledger."`, table with Stripe/Ledger minutes, drawer stepper, diff table, cause sentence per UX §7, **Apply $2.00 correction** (amount from `delta_cents`), **Release without changes** (reason dialog), **Recheck**; focus returns to the row on close); S5 (timeline grouped by day, filter chips, chain badge `"Chain verified · {n} records"` / `"Chain broken at record #{id}"`, **Verify now**).

- [ ] **Step 1: Write the failing tests** — given one `held` verification with `diff_json {stripe_quantity: 40140, ledger_quantity: 40120, delta_minutes: 20, delta_cents: 200}`: banner text present; opening the row shows `"Stripe has 20 more minutes than your call ledger. No call record backs them."` and a button named "Apply $2.00 correction"; clicking it POSTs to `/invoices/in_b/correct`; as `sales@` the button is disabled. Audit: `verifyAudit` returning `ok: false, broken_at_id: 7` renders `"Chain broken at record #7"`.
- [ ] **Step 2: Run to verify failure** — `cd frontend && npm test -- invoices` · Expected: FAIL.
- [ ] **Step 3: Implement both pages.**
- [ ] **Step 4: Run to verify pass** — Expected: PASS.
- [ ] **Step 5: Commit** — `git add frontend && git commit -m "feat: verified invoices drawer and audit timeline"`

---

### Task 21: Setup screen, Demo console, presenting mode

**Files:**
- Create: `frontend/src/app/dashboard/setup/page.tsx`, `frontend/src/components/DemoConsole.tsx`, `frontend/src/app/dashboard/setup/__tests__/setup.test.tsx`
- Modify: `frontend/src/components/AppShell.tsx` (Demo drawer, `?present=1` / key `P` toggles `data-present` on `<html>`), `frontend/src/app/globals.css` (presenting-mode rules), `frontend/src/app/page.tsx` (home copy: Margin Guard pitch line, keep FAQ structure)

**Interfaces:**
- Consumes: `getSetupStatus`, `setMode`, `createCheckoutLink`, `syncStripe`, demo helpers, CodeTabs, Stepper, SegmentedControl.
- Produces: S6 (4-step checklist from `/setup/status`, code tabs with snippets from `sdk/README.md` and **Copy** → "Copied", Shadow/Enforce control (finance only), **Create Checkout link** → toast with URL + "Open"), S7 Demo console (5 steps; **Advance clock to period end** disabled until every stripe-sync row is `ok`; progress bar from `/demo/progress`).

- [ ] **Step 1: Write the failing tests** — status with `first_call.ok=false` shows `"Waiting for your first call…"`; clicking **Copy** on the Python tab writes text containing `mp.record_calls(` to a mocked `navigator.clipboard` and shows "Copied"; Demo console: with stripe-sync `[{"ok": true}, {"ok": false}]` the "Advance clock to period end" button is disabled, with all `ok` it is enabled.
- [ ] **Step 2: Run to verify failure** — `cd frontend && npm test -- setup` · Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass** — `cd frontend && npm test && npm run build` · Expected: PASS + build OK.
- [ ] **Step 5: Commit** — `git add frontend && git commit -m "feat: integration setup, demo console and presenting mode"`

---

### Task 22: Rehearsal script, ops wiring, write-up

**Files:**
- Create: `backend/scripts/rehearse.py`, `Makefile`, `docs/one-pager.md`
- Modify: `docker-compose.yml` (worker env: all Stripe + new settings; backend `DEMO_CONSOLE: ${DEMO_CONSOLE:-false}`), `.env.example`, `README.md` (Margin Guard quickstart first; legacy MVP section kept below), `docs/architecture.md` (replace diagram with spec §7)

**Interfaces:**
- Consumes: every API above over HTTP (`httpx` against `http://localhost:8000`, logs in as `finance@aurva.example`).
- Produces: `make up` (compose up), `make test` (backend + frontend + SDK tests), `make stripe-bootstrap` (catalog), `make demo-reset` (drop DB volume, `up`, bootstrap `--seed-demo --mode enforce`), `make webhooks` (`stripe listen --forward-to localhost:8000/api/v1/billing/webhook`), `make rehearse`; `rehearse.py` runs: simulate (wait until `running=false`) → poll stripe-sync until all `ok` (timeout 300 s) → inject 20 duplicate minutes on Bluefin → wait 60 s → advance clock → poll `/invoices` until Bluefin `held` and others `paid` (timeout 300 s) → correct Bluefin → poll until `paid` → `GET /audit/verify` both `ok` → prints `REHEARSAL OK` with elapsed time; any timeout prints the last observed state and exits 1.
- `docs/one-pager.md`: problem, named customer + price (spec §2), how it works (R1/R4), Stripe products used (spec §11), demo steps, enterprise roadmap — fits one page.

- [ ] **Step 1: Write `rehearse.py`, Makefile, compose/env/README/one-pager changes.**
- [ ] **Step 2: Full local test pass** — Run: `make test` · Expected: all suites PASS.
- [ ] **Step 3: Sandbox rehearsal** — Run: `make demo-reset && make webhooks` (separate terminal) then `make rehearse` · Expected: final line `REHEARSAL OK` within ~6 minutes; Stripe Dashboard shows Bluefin's invoice with the line `Correction: 20 unverified minutes removed (MarginPulse)` and all three invoices paid with ···4242.
- [ ] **Step 4: Manual Checkout check** — Setup → Create Checkout link → pay with `4242 4242 4242 4242` → Harbor Telecare appears on Margin Pulse with "No usage yet"; its first invoice shows **Not checked**.
- [ ] **Step 5: Commit** — `git add -A ':!Ref_document' && git commit -m "chore: rehearsal script, Makefile, compose worker and submission one-pager"`

---

## Showcase-day checklist (not a task — run Sun morning)
`make demo-reset` · `make webhooks` · `make rehearse` (expect `REHEARSAL OK`) · `make demo-reset` again for a clean stage state · phone hotspot ready · browser at 125% zoom with `?present=1` · Stripe Dashboard tab open on the test clock · backup 2–3 min video recorded from a rehearsal run.
