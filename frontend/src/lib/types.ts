/**
 * Response shapes for the MarginPulse API (`/api/v1`).
 *
 * Typed from backend/app/routers/{calls,margin,plans,deals,invoices,audit,setup,demo,accounts,stripe_connection}.py,
 * backend/app/plans.py and the auth routes in backend/app/main.py.
 *
 * Units (product spec §5): money in integer **cents**, costs and tier prices in integer **micros** (1 USD =
 * 1,000,000), margins and floors in **basis points** (2500 = 25%).
 * Times (ruling R-15): `period_start`, `period_end`, `effective_at`, `notice_due_at` are unix seconds;
 * `created_at`, `started_at`, `first_seen_at`, `updated_at` are ISO-8601 strings in UTC — some arrive without an
 * offset (SQLite's naive datetimes), and `toDate` in lib/format.ts reads those as UTC too.
 */

export type UnixSeconds = number;
export type IsoDateTime = string;

// --- auth -------------------------------------------------------------------------------------------------

export type Role = "finance_admin" | "deal_desk";

/** A company's usage unit (self-serve spec §4). `null` on a tenant means not picked yet (reads as minutes). */
export type Unit = "minutes" | "tokens" | "requests" | "custom";

/** Feature flags for the Stripe extras (C, D, F); a flag that is off hides the extra's UI. */
export type Features = { cancel_at_source: boolean; usage_alerts: boolean; quotes: boolean };

/**
 * The signed-in user's company, from `tenant_summary` in backend/app/tenants.py. `per` is how many meter units one
 * price covers (1000 for tokens); `price_suffix` is "/min", "/1K tokens", "/request" or "/<custom label>".
 */
export type TenantSummary = {
  id: string;
  name: string;
  source: "seeded" | "self_serve";
  usage_unit: Unit | null;
  unit_label: string | null;
  per: number;
  price_suffix: string;
  singular: string;
  plural: string;
  stripe_connected: boolean;
  stripe_account_id: string | null;
  features: Features;
};

/**
 * `GET /auth/me`. The backend sends `role`; it stays optional so a missing one fails safe (R-41): no finance-admin
 * actions, and the shell hides the role chip. `tenant` is optional for the same reason: without it, minutes.
 */
export type Me = { email: string; customer_id: string; role?: Role | null; tenant?: TenantSummary };
export type LoginResponse = { user: Me };
export type RegisterBody = { company_name: string; email: string; password: string };

// --- team (backend/app/routers/accounts.py) ----------------------------------------------------------------

export type TeamMember = { email: string; role: Role; created_at: IsoDateTime };
export type TeamList = { members: TeamMember[] };
/** `POST /team`: the temporary password is in this response only. */
export type NewTeamMember = { email: string; role: Role; temporary_password: string };

// --- Stripe connection (backend/app/connection.py) ---------------------------------------------------------

export type StripeConnection = {
  connected: boolean;
  account_id: string | null;
  account_name: string | null;
  connected_at: IsoDateTime | null;
};
/** `PUT /stripe/connection`. The key is never echoed. */
export type StripeConnected = { account_id: string | null; account_name: string; connected_at: IsoDateTime };

// --- margin -----------------------------------------------------------------------------------------------

export type EnforcementMode = "shadow" | "enforce";
export type MarginStatus = "healthy" | "at_risk" | "below_floor" | "no_usage";
export type CostComponent = "stt" | "llm" | "tts" | "telephony";
/**
 * Cost per display unit (per billable minute, per 1K tokens, …) by component, in micros. Aurva's keys are the four
 * voice components; a self-serve company's keys are whatever cost names it sends.
 */
export type CostMix = Record<string, number>;

/** `unit` as the margin and invoice endpoints send it (backend `UnitSpec`). */
export type UnitSpec = { unit: Unit; per: number; singular: string; plural: string; price_suffix: string };

/** One customer's snapshot. `no_usage` (ruling R-13) has null price/cost per minute and null margin. */
export type MarginSnapshot = {
  end_customer_id: string;
  external_ref: string;
  name: string;
  country: string;
  plan_key: string;
  minutes: number;
  revenue_cents: number;
  cost_micros: number;
  price_micros_per_min: number | null;
  cost_micros_per_min: number | null;
  margin_bps: number | null;
  status: MarginStatus;
  cost_mix_micros_per_min: CostMix;
};

export type LatestCall = {
  call_id: string;
  customer: string | null;
  started_at: IsoDateTime;
  billable_minutes: number;
  cost_total_micros: number;
};

/** One fired usage alert of this period (`GET /margin/customers` → `alerts`; empty when the feature is off). */
export type UsageAlert = {
  end_customer_id: string;
  name: string;
  /** In meter units (raw tokens, billable minutes). */
  threshold_units: number;
  value: number | null;
  /** Unix seconds. */
  triggered_at: UnixSeconds;
  /** "{name} passed {threshold} {unit plural} this period". */
  message: string;
};

/** `GET /margin/customers` — sorted worst margin first, `no_usage` last. */
export type MarginList = {
  customers: MarginSnapshot[];
  totals: {
    minutes: number;
    revenue_cents: number;
    cost_micros: number;
    margin_bps: number | null;
    below_floor_count: number;
  };
  policy: { floor_bps: number; enforcement_mode: EnforcementMode };
  period: { start: UnixSeconds | null; end: UnixSeconds | null };
  latest_calls: LatestCall[];
  /** The company's unit; absent reads as minutes. */
  unit?: UnitSpec;
  /** Usage alerts that fired this period, newest first; absent or empty when the feature is off. */
  alerts?: UsageAlert[];
};

/** `PUT /customers/{id}/alert`. */
export type UsageAlertSet = { end_customer_id: string; threshold_units: number | null; stripe_alert_id: string | null };

export type CostBasis = { micros_per_min: number; minutes: number; source: "trailing_30d" | "default" };

export type RecentCall = {
  call_id: string;
  started_at: IsoDateTime;
  duration_seconds: number;
  billable_minutes: number;
  cost_total_micros: number;
};

/** The tenant's margin policy as the customer detail returns it (ruling R-44). */
export type MarginPolicy = { floor_bps: number; at_risk_band_bps: number; enforcement_mode: EnforcementMode };

/** `GET /margin/customers/{id}`. R-44: carries the policy and the Stripe customer id. */
export type MarginDetail = MarginSnapshot & {
  stripe_customer_id: string | null;
  policy: MarginPolicy;
  basis: CostBasis;
  min_price_micros_per_min: number;
  recent_calls: RecentCall[];
  deals: Deal[];
  unit?: UnitSpec;
};

/**
 * Graduated tier: `up_to` is the cumulative count of display units where the tier ends (`null` = no end), and
 * `unit_amount_micros` the price per display unit (per minute, per 1K tokens, per request or per custom unit).
 */
export type PlanTier = { up_to: number | null; unit_amount_micros: number };
export type Collection = { method: "charge_automatically" | "send_invoice"; days_until_due: number | null };
export type PlanStripeIds = { product_id: string | null; platform_price_id: string | null; metered_price_id: string | null };
export type Plan = {
  plan_key: string;
  name: string;
  /** Bumped by every edit; each version has its own Stripe prices. */
  version: number;
  platform_fee_cents: number;
  tiers: PlanTier[];
  collection: Collection;
  /** "cost_weighted": billed units are scaled to each event's cost so the target margin holds. */
  billing_basis?: "flat" | "cost_weighted";
  target_margin_pct?: number | null;
  stripe: PlanStripeIds;
};
/**
 * `GET /plans` (ruling R-48): standard and premium first, then the rest by key. `unit` is minutes until the
 * company picks one; `unit_label` is set for custom units only.
 */
export type PlanList = { unit: Unit; unit_label: string | null; per: number; price_suffix: string; plans: Plan[] };
/** `POST /plans` and `PUT /plans/{key}` (backend/app/plans.py `PlanIn`). `unit` only with the first plan. */
export type PlanTierBody = { up_to_display: number | null; unit_amount_micros: number };
export type PlanBody = {
  name: string;
  platform_fee_cents: number;
  tiers: PlanTierBody[];
  collection: Collection;
  unit?: Unit;
  unit_label?: string;
  billing_basis?: "flat" | "cost_weighted";
  target_margin_pct?: number;
};

// --- deals ------------------------------------------------------------------------------------------------

export type DealKind = "discount" | "reprice";
export type DiscountDuration = "once" | "forever";
/** Ruling R-16: `applying` is the write-ahead state, `failed` carries `last_error` and can be retried. */
export type DealStatus =
  | "allowed"
  | "blocked"
  | "would_block"
  | "override_pending"
  | "overridden"
  | "applying"
  | "applied"
  | "failed";
export type RequesterKind = "user" | "api" | "agent";

/** R1 verdict (`POST /deals/evaluate`, and `decision` on a deal). */
export type Decision = {
  allowed: boolean;
  rule: "R1";
  cost_micros_per_min: number;
  min_price_micros_per_min: number;
  price_micros_per_min: number;
  margin_bps_after: number | null;
  volume_minutes: number;
  basis_source: "trailing_30d" | "default";
  explanation: string;
};

export type DealParams =
  | { percent_off: number; duration: DiscountDuration }
  | { plan_key: string };

export type Deal = {
  id: string;
  end_customer_id: string;
  customer: string | null;
  kind: DealKind;
  params: DealParams;
  status: DealStatus;
  requested_by: string;
  requester_kind: RequesterKind;
  decision: (Decision & { last_error?: string; override_requested_by?: string }) | null;
  approver: string | null;
  override_reason: string | null;
  stripe_object_id: string | null;
  last_error: string | null;
  effective_at: UnixSeconds | null;
  notice_due_at: UnixSeconds | null;
  created_at: IsoDateTime;
  /** Only present when the quotes flag is on; `quote_pdf_url` is a same-origin MarginPulse route, not a Stripe URL. */
  stripe_quote_id?: string | null;
  quote_pdf_url?: string | null;
};

export type DealList = { items: Deal[]; pending: Deal[] };

export type EvaluateDealBody = {
  end_customer_id: string;
  kind: DealKind;
  percent_off?: number;
  plan_key?: string;
};
export type SubmitDealBody = EvaluateDealBody & { duration?: DiscountDuration };

// --- invoices ---------------------------------------------------------------------------------------------

export type InvoiceStatus =
  | "verifying"
  | "waiting"
  | "verified"
  | "sent"
  | "held"
  | "released"
  | "paid"
  | "payment_failed"
  | "not_checked"
  | "shadow_match"
  | "shadow_mismatch";

/** Ruling R-21: a held invoice Stripe charged before MarginPulse verified it carries this reason. */
export const CHARGED_OUTSIDE_REASON = "charged outside MarginPulse before verification";

/** `diff_json` as written by backend/app/verification.py. Every key is optional; unknown keys pass through. */
export type InvoiceDiff = {
  stripe_quantity?: number;
  ledger_quantity?: number;
  delta_minutes?: number;
  delta_cents?: number;
  reason?: string;
  pending_batches?: number;
  stripe_status?: string;
  card_last4?: string | null;
  last_error?: string;
  stripe_payment_failed?: boolean;
  [key: string]: unknown;
};

export type Invoice = {
  stripe_invoice_id: string;
  end_customer_id: string;
  customer: string | null;
  period_start: UnixSeconds | null;
  period_end: UnixSeconds | null;
  status: InvoiceStatus;
  stripe_quantity: number | null;
  ledger_quantity: number | null;
  stripe_amount_cents: number | null;
  expected_amount_cents: number | null;
  correction_cents: number | null;
  invoice_total_cents: number | null;
  ledger_cost_micros: number | null;
  realized_margin_bps: number | null;
  card_last4: string | null;
  /** Net-30 invoices are sent to the customer (`send_invoice`) instead of charged to a card. */
  collection_method?: "charge_automatically" | "send_invoice";
  hosted_invoice_url?: string | null;
  /** Unix seconds; set once a send_invoice invoice is sent. */
  due_date?: UnixSeconds | null;
  /** The footer written to the invoice (paid/sent), as the API returns it. */
  footer_text?: string | null;
  /** The footer that will be written once a held/waiting invoice charges. */
  footer_preview?: string | null;
  diff_json: InvoiceDiff | null;
  first_seen_at: IsoDateTime;
  updated_at: IsoDateTime;
};

export type InvoiceList = { items: Invoice[]; held_count: number; unit?: UnitSpec };

// --- audit ------------------------------------------------------------------------------------------------

export type AuditKind = "decisions" | "invoices" | "calls" | "settings";
export type ActorKind = "user" | "api" | "agent" | "system" | string;

export type AuditEvent = {
  id: number;
  actor: string;
  actor_kind: ActorKind;
  action: string;
  subject_type: string;
  subject_id: string;
  details: Record<string, unknown>;
  created_at: IsoDateTime;
};

export type AuditList = { items: AuditEvent[] };

/** Ruling R-9: `ok: false` with `broken_at_id: null` means records are missing (not a tampered row). */
export type ChainReport = { ok: boolean; length: number; broken_at_id: number | null; reason: string | null };
export type AuditVerify = { calls: ChainReport; audit: ChainReport };

// --- setup (backend/app/routers/setup.py) -------------------------------------------------------------------

export type SetupCheckKey = "stripe" | "meter" | "plans" | "first_call" | "webhooks" | "meter_delivery";
export type SetupCheck = { key: SetupCheckKey; ok: boolean; detail: string };
export type SetupStatus = {
  checks: SetupCheck[];
  mode: EnforcementMode;
  time_to_first_call_seconds: number | null;
  policy: { floor_bps: number; notice_days: number; default_cost_micros_per_min: number; min_basis_minutes: number };
};
/** `plan_key` picks the card plan the Checkout subscribes to (backend default: "standard", Aurva's plan). */
export type CheckoutLinkBody = { name: string; country: string; external_ref: string; plan_key?: string };

// --- customers (backend/app/routers/customers.py) -----------------------------------------------------------

/** `POST /customers`: a net-30 (send_invoice) customer on one of the company's invoice plans. */
export type AddCustomerBody = { name: string; email: string; country: string; external_ref: string; plan_key: string };
export type AddedCustomer = {
  id: string;
  external_ref: string;
  name: string;
  plan_key: string;
  stripe_customer_id: string;
  stripe_subscription_id: string;
  collection: Collection;
};

// --- API keys (legacy routes in backend/app/main.py) --------------------------------------------------------

export type ApiKeyItem = { id: number; name: string; created_at: IsoDateTime; revoked_at: IsoDateTime | null; is_active: boolean };
export type ApiKeyList = { items: ApiKeyItem[] };
/** `POST /auth/api-keys`: the full key is in this response only. */
export type NewApiKey = { id: number; name: string; api_key: string; created_at: IsoDateTime };

// --- demo console (backend/app/routers/demo.py; 404 unless dev + DEMO_CONSOLE, finance admin only) ----------

export type DemoProgress = { running: boolean; calls_done: number; calls_total: number; error: string | null };
export type DemoStripeSyncRow = {
  external_ref: string;
  name: string;
  ledger_minutes: number;
  stripe_minutes: number;
  pending_minutes: number;
  /** Duplicate minutes the demo console injected into this Stripe window (audit-backed, R-53). */
  injected_minutes: number;
  /** stripe == ledger + injected and nothing pending — the backend's verdict; the console gates on it alone. */
  ok: boolean;
  /** Identifiers MarginPulse itself injected that Stripe can still cancel (empty when none / not allowed). */
  cancellable?: CancellableUsage[];
  cancel_allowed?: boolean;
  end_customer_id?: string;
  reason?: string | null;
};
export type DemoStripeSync = { customers: DemoStripeSyncRow[] };

/** A usage identifier MarginPulse recorded that Stripe can still withdraw (24 h window, before the period closes). */
export type CancellableUsage = { identifier: string; units: number };
/** `GET /usage/reconcile` rows (backend/app/reconcile.py): the ledger vs Stripe per end customer. */
export type ReconcileRow = {
  end_customer_id: string;
  external_ref: string;
  name: string;
  ledger_units: number;
  stripe_units: number;
  pending_units: number;
  surplus_units: number;
  cancellable: CancellableUsage[];
  cancel_allowed: boolean;
  reason: string | null;
};
export type Reconcile = { customers: ReconcileRow[]; note: string };
export type CancelResult = { cancelled: string[]; note?: string };
