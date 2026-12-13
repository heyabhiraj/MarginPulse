/**
 * Typed client for the MarginPulse API. Every call goes through `api()`: same-origin `/api/v1` (Next rewrites
 * it to the backend), the session cookie (`credentials: "include"`), JSON in and out, and the backend's error
 * envelope `{"error": {"code", "message", "request_id"}}` turned into an `ApiError`.
 */
import type {
  UsageAlertSet,
  AddCustomerBody,
  AddedCustomer,
  ApiKeyList,
  AuditKind,
  AuditList,
  AuditVerify,
  CancelResult,
  CheckoutLinkBody,
  Deal,
  DealList,
  Decision,
  DemoProgress,
  DemoStripeSync,
  EnforcementMode,
  EvaluateDealBody,
  Invoice,
  InvoiceList,
  LoginResponse,
  MarginDetail,
  MarginList,
  Me,
  NewApiKey,
  NewTeamMember,
  Plan,
  PlanBody,
  PlanList,
  Reconcile,
  RegisterBody,
  Role,
  SetupStatus,
  StripeConnected,
  StripeConnection,
  SubmitDealBody,
  TeamList,
} from "./types";

export const API_PREFIX = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId?: string;
  readonly details?: unknown;

  constructor(status: number, code: string, message: string, requestId?: string, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

/** Wrap anything thrown (network failure, bug) as an ApiError so callers handle one shape. */
export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  const message = error instanceof Error && error.message ? error.message : "Could not reach MarginPulse.";
  return new ApiError(0, "network_error", message);
}

type ErrorBody = {
  error?: { code?: unknown; message?: unknown; request_id?: unknown; details?: unknown };
  detail?: unknown;
};

function messageOf(value: unknown): string | undefined {
  if (typeof value === "string" && value.trim()) return value;
  return undefined;
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const url = path.startsWith(`${API_PREFIX}/`) ? path : `${API_PREFIX}${path.startsWith("/") ? "" : "/"}${path}`;
  const headers = new Headers(init.headers);
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  if (typeof init.body === "string" && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");

  let response: Response;
  try {
    response = await fetch(url, { ...init, headers, credentials: "include" });
  } catch (error) {
    throw toApiError(error);
  }

  let body: unknown;
  try {
    body = await response.json();
  } catch {
    body = undefined; // empty or non-JSON body
  }

  if (!response.ok) {
    const envelope = (body ?? {}) as ErrorBody;
    const err = envelope.error ?? {};
    // `?.` because test doubles often stub only `ok` and `json()`.
    const requestId = messageOf(err.request_id) ?? response.headers?.get?.("X-Request-ID") ?? undefined;
    // Starlette's own 404/405 (unknown route) skip the envelope and send {"detail": "Not Found"}.
    const message = messageOf(err.message) ?? messageOf(envelope.detail) ?? (response.statusText || "Request failed");
    throw new ApiError(response.status ?? 0, messageOf(err.code) ?? "http_error", message, requestId, err.details);
  }
  return body as T;
}

const post = <T>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
const put = <T>(path: string, body: unknown) => api<T>(path, { method: "PUT", body: JSON.stringify(body) });
const del = <T>(path: string) => api<T>(path, { method: "DELETE" });
const id = encodeURIComponent;

// --- auth (legacy routes in backend/app/main.py) ------------------------------------------------------------

export const me = () => api<Me>("/auth/me");
export const login = (email: string, password: string) => post<LoginResponse>("/auth/login", { email, password });
export const logout = () => post<{ logged_out: boolean }>("/auth/logout");
/** A new company and its first finance admin; signs them in (session cookie) like `login`. 409 if the email exists. */
export const register = (body: RegisterBody) => post<LoginResponse>("/auth/register", body);

// --- API keys (the company's keys for `/calls` and `/usage`) -----------------------------------------------

export const listApiKeys = () => api<ApiKeyList>("/auth/api-keys");
/** The full key is in this response only. */
export const createApiKey = (name: string) => post<NewApiKey>("/auth/api-keys", { name });

// --- team (finance admins add members; everyone can list) ---------------------------------------------------

export const listTeam = () => api<TeamList>("/team");
/** The temporary password is in this response only. */
export const addTeamMember = (email: string, role: Role) => post<NewTeamMember>("/team", { email, role });

// --- Stripe connection (the company's own test key; never echoed back) -------------------------------------

export const getStripeConnection = () => api<StripeConnection>("/stripe/connection");
/** 400 with the backend's sentence for a live, malformed or rejected key. */
export const connectStripe = (apiKey: string, accountLabel?: string) =>
  put<StripeConnected>("/stripe/connection", { api_key: apiKey, account_label: accountLabel || undefined });
export const disconnectStripe = () => del<{ connected: false }>("/stripe/connection");

// --- margin -----------------------------------------------------------------------------------------------

export const getMarginCustomers = (period: "current" | "previous" = "current") =>
  api<MarginList>(period === "previous" ? "/margin/customers?period=previous" : "/margin/customers");
export const getMarginCustomer = (customerId: string) => api<MarginDetail>(`/margin/customers/${id(customerId)}`);
/** Plain-language reading of one customer's margin (Gemini; aggregate numbers only). 503 when the server has no key. */
export type MarginExplanation = { text: string; model: string; sent: Record<string, unknown> };
export const explainMargin = (customerId: string) =>
  post<MarginExplanation>(`/margin/customers/${id(customerId)}/explain`);
/** Ruling R-48: the tenant's unit and pricing plans with their graduated tiers, platform fee and Stripe ids. */
export const getPlans = () => api<PlanList>("/plans");
/** Plan builder (finance admins of self-serve companies): creates the meter, product and prices in their Stripe. */
export const createPlan = (body: PlanBody) => post<Plan>("/plans", body);
/** New Stripe prices (version + 1); the old ones are archived but keep billing existing subscriptions. */
export const updatePlan = (planKey: string, body: PlanBody) => put<Plan>(`/plans/${id(planKey)}`, body);

// --- deals ------------------------------------------------------------------------------------------------

/** Dry run: no record, no Stripe call. */
export const evaluateDeal = (body: EvaluateDealBody) => post<Decision>("/deals/evaluate", body);
export const submitDeal = (body: SubmitDealBody) => post<Deal>("/deals", body);
export const listDeals = () => api<DealList>("/deals");
export const requestOverride = (dealId: string) => post<Deal>(`/deals/${id(dealId)}/override-request`);
export const approveOverride = (dealId: string, reason: string) => post<Deal>(`/deals/${id(dealId)}/approve`, { reason });
/** Ruling R-16: re-run a `failed` deal (idempotent on the Stripe side). */
export const retryDeal = (dealId: string) => post<Deal>(`/deals/${id(dealId)}/retry`);
/** Create (or return the existing) Stripe quote for an applied or overridden deal. */
export const createQuote = (dealId: string) => post<Deal>(`/deals/${id(dealId)}/quote`);

// --- invoices ---------------------------------------------------------------------------------------------

export const listInvoices = () => api<InvoiceList>("/invoices");
export const recheckInvoice = (invoiceId: string) => post<Invoice>(`/invoices/${id(invoiceId)}/recheck`);
/** A short-lived Stripe Customer Portal session URL: request it on click, never prefetch. */
export const createPortalLink = (endCustomerId: string) => post<{ url: string }>(`/customers/${id(endCustomerId)}/portal`);
export const correctInvoice = (invoiceId: string) => post<Invoice>(`/invoices/${id(invoiceId)}/correct`);
export const releaseInvoice = (invoiceId: string, reason: string) =>
  post<Invoice>(`/invoices/${id(invoiceId)}/release`, { reason });

// --- audit ------------------------------------------------------------------------------------------------

export const listAudit = (opts: { kind?: AuditKind; limit?: number } = {}) => {
  const qs = new URLSearchParams();
  if (opts.kind) qs.set("kind", opts.kind);
  if (opts.limit) qs.set("limit", String(opts.limit));
  const query = qs.toString();
  return api<AuditList>(`/audit${query ? `?${query}` : ""}`);
};
export const verifyAudit = () => api<AuditVerify>("/audit/verify");

// --- setup --------------------------------------------------------------------------------------------------

export const getSetupStatus = () => api<SetupStatus>("/setup/status");
export const setMode = (mode: EnforcementMode) => put<{ mode: EnforcementMode }>("/setup/mode", { mode });
/** Card plans. `plan_key` is left out for Aurva's default (standard). */
export const createCheckoutLink = (body: CheckoutLinkBody) => post<{ url: string }>("/setup/checkout-link", body);
export const syncStripe = () => post<{ imported: number }>("/setup/sync-stripe");

// --- customers ----------------------------------------------------------------------------------------------

/** Net-30 plans: creates the Stripe customer and its send_invoice subscription. 409 for a card plan or a used reference. */
export const addCustomer = (body: AddCustomerBody) => post<AddedCustomer>("/customers", body);

/** Usage alert (finance admins, `features.usage_alerts`): `thresholdUnits` in meter units, or null to remove it. */
export const setUsageAlert = (endCustomerId: string, thresholdUnits: number | null) =>
  put<UsageAlertSet>(`/customers/${id(endCustomerId)}/alert`, { threshold_units: thresholdUnits });

// --- demo console (404 unless APP_ENV=development and DEMO_CONSOLE=true; finance admins only) ----------------

/** Starts the month simulation; 409 if one is already running. Returns the progress snapshot. */
export const demoSimulate = () => post<DemoProgress>("/demo/simulate");
export const demoProgress = () => api<DemoProgress>("/demo/progress");
export const demoStripeSync = () => api<DemoStripeSync>("/demo/stripe-sync");
export const demoInjectDuplicate = (endCustomerId: string, minutes = 20) =>
  post<{ identifier: string; minutes: number }>("/demo/inject-duplicate", { end_customer_id: endCustomerId, minutes });
export const getReconcile = () => api<Reconcile>("/usage/reconcile");
export const cancelAtSource = (endCustomerId: string, identifiers: string[]) =>
  post<CancelResult>("/usage/cancel-at-source", { end_customer_id: endCustomerId, identifiers });
export const demoAdvanceClock = () => post<{ advanced_to: number }>("/demo/advance-clock");

// --- costs: rate card and provider checks -----------------------------------------------------------------

export type Rate = {
  provider: string;
  model: string;
  input_per_million_usd: string | null;
  output_per_million_usd: string | null;
  cached_input_per_million_usd: string | null;
};
export type RateBody = {
  provider: string;
  model: string;
  input_per_million_usd: string;
  output_per_million_usd: string;
  cached_input_per_million_usd?: string;
};
export type ProviderDrift = {
  provider: string;
  days: number;
  reported_micros: number;
  reported_calls: number;
  provider_micros: number | null;
  drift_micros: number | null;
  drift_pct: number | null;
  error: string | null;
};
export const getRates = () => api<{ rates: Rate[] }>("/rates");
export const putRate = (body: RateBody) => put<Rate>("/rates", body);
export const deleteRate = (provider: string, model: string) => del<{ deleted: boolean }>(`/rates/${id(provider)}/${id(model)}`);
export const getProviders = () => api<{ providers: { provider: string; connected: boolean }[] }>("/providers");
export const connectProvider = (provider: string, adminKey: string) =>
  put<{ provider: string; connected: boolean }>(`/providers/${id(provider)}`, { admin_key: adminKey });
export const disconnectProvider = (provider: string) => del<{ provider: string; connected: boolean }>(`/providers/${id(provider)}`);
export const getProviderDrift = () => api<{ providers: ProviderDrift[] }>("/providers/drift?days=30");
