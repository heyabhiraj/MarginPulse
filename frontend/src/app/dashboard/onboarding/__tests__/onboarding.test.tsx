import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";

const nav = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), pathname: "/dashboard/onboarding" }));
vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useRouter: () => ({ push: nav.push, replace: nav.replace, prefetch: vi.fn(), back: vi.fn() }),
  useParams: () => ({}),
}));

import OnboardingPage from "../page";
import MarginPulsePage from "../../page";
import { onboardingState, STRIPE_PERMISSIONS } from "../_onboarding/steps";
import { usageSnippets } from "../../setup/_setup/snippets";
import { AppShell } from "../../../../components/AppShell";
import { ToastProvider } from "../../../../components/Toast";
import { unitView } from "../../../../lib/units";
import type {
  MarginSnapshot,
  Me,
  Plan,
  PlanList,
  SetupStatus,
  StripeConnection,
  TenantSummary,
} from "../../../../lib/types";
import { marginList } from "../../__tests__/fixtures";

// --- API stub keyed by "METHOD /path" ---------------------------------------------------------------------

type Reply = { status?: number; body: unknown };
type Route = Reply | ((body: unknown) => Reply);

const ME = "GET /api/v1/auth/me";
const CONNECTION = "GET /api/v1/stripe/connection";
const CONNECT = "PUT /api/v1/stripe/connection";
const PLANS = "GET /api/v1/plans";
const CREATE_PLAN = "POST /api/v1/plans";
const MARGIN = "GET /api/v1/margin/customers";
const STATUS = "GET /api/v1/setup/status";
const MODE = "PUT /api/v1/setup/mode";
const ADD_CUSTOMER = "POST /api/v1/customers";
const CHECKOUT = "POST /api/v1/setup/checkout-link";
const KEYS = "GET /api/v1/auth/api-keys";
const CREATE_KEY = "POST /api/v1/auth/api-keys";
const INVOICES = "GET /api/v1/invoices";

function mockApi(routes: Record<string, Route>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = (init?.method ?? "GET").toUpperCase();
    const path = String(input).replace(/\?.*$/, "");
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    const entry = routes[`${method} ${path}`];
    const reply = typeof entry === "function" ? entry(body) : entry ?? { status: 404, body: { detail: "Not Found" } };
    const status = reply.status ?? 200;
    return { ok: status < 400, status, headers: new Headers(), json: async () => reply.body };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function callsTo(fetchMock: ReturnType<typeof mockApi>, key: string): unknown[] {
  const [method, path] = key.split(" ");
  return fetchMock.mock.calls
    .filter(([input, init]) => String(input).replace(/\?.*$/, "") === path && (init?.method ?? "GET").toUpperCase() === method)
    .map(([, init]) => (typeof init?.body === "string" ? JSON.parse(init.body) : undefined));
}

async function flush() {
  await act(async () => {
    for (let i = 0; i < 20; i++) await Promise.resolve();
  });
}

const apiError = (status: number, message: string): Reply => ({
  status,
  body: { error: { code: "request_error", message, request_id: "req_1" } },
});

// --- fixtures ---------------------------------------------------------------------------------------------

const FEATURES = { cancel_at_source: false, usage_alerts: false, quotes: false };
const ACME: TenantSummary = {
  id: "acme-legal-x7k2",
  name: "Acme Legal",
  source: "self_serve",
  usage_unit: null,
  unit_label: null,
  per: 1,
  price_suffix: "/min",
  singular: "minute",
  plural: "minutes",
  stripe_connected: false,
  stripe_account_id: null,
  features: FEATURES,
};
const AURVA: TenantSummary = { ...ACME, id: "aurva", name: "Aurva", source: "seeded", usage_unit: "minutes" };
const OWNER: Me = { email: "owner@acme.example", customer_id: ACME.id, role: "finance_admin", tenant: ACME };
const SALES: Me = { ...OWNER, email: "sales@acme.example", role: "deal_desk" };

const NOT_CONNECTED: StripeConnection = { connected: false, account_id: null, account_name: null, connected_at: null };
const CONNECTED: StripeConnection = {
  connected: true,
  account_id: "acct_1Acme",
  account_name: "Acme Legal",
  connected_at: "2026-12-11T10:00:00Z",
};

const NO_PLANS: PlanList = { unit: "minutes", unit_label: null, per: 1, price_suffix: "/min", plans: [] };
const tokenPlans = (plans: Plan[]): PlanList => ({ unit: "tokens", unit_label: null, per: 1000, price_suffix: "/1K tokens", plans });

const GROWTH_NET30: Plan = {
  plan_key: "growth",
  name: "Growth",
  version: 1,
  platform_fee_cents: 50_000,
  tiers: [{ up_to: null, unit_amount_micros: 2_000 }],
  collection: { method: "send_invoice", days_until_due: 30 },
  stripe: { product_id: "prod_1Growth", platform_price_id: "price_1Fee", metered_price_id: "price_1Usage" },
};
const STARTER_CARD: Plan = {
  ...GROWTH_NET30,
  plan_key: "starter",
  name: "Starter",
  platform_fee_cents: 0,
  collection: { method: "charge_automatically", days_until_due: null },
};

const ACME_C1: MarginSnapshot = {
  end_customer_id: "ec_acme_c1",
  external_ref: "acme_c1",
  name: "Contoso Law",
  country: "US",
  plan_key: "growth",
  minutes: 0,
  revenue_cents: 0,
  cost_micros: 0,
  price_micros_per_min: null,
  cost_micros_per_min: null,
  margin_bps: null,
  status: "no_usage",
  cost_mix_micros_per_min: { stt: 0, llm: 0, tts: 0, telephony: 0 },
};

function status(firstCall: boolean, mode: SetupStatus["mode"] = "shadow"): SetupStatus {
  return {
    checks: [
      { key: "stripe", ok: true, detail: "Test mode · acct_1Acme" },
      { key: "meter", ok: true, detail: "Meter mp_usage_acme_legal_x7k2 connected" },
      { key: "plans", ok: true, detail: "1 plan synced" },
      firstCall
        ? { key: "first_call", ok: true, detail: "First call received 4s ago" }
        : { key: "first_call", ok: false, detail: "Waiting for your first call…" },
      { key: "webhooks", ok: false, detail: "No Stripe events yet — run make webhooks" },
      { key: "meter_delivery", ok: true, detail: "All usage delivered to Stripe" },
    ],
    mode,
    time_to_first_call_seconds: firstCall ? 95 : null,
    policy: { floor_bps: 2500, notice_days: 14, default_cost_micros_per_min: 60_000, min_basis_minutes: 500 },
  };
}

type World = {
  me?: Me;
  connection?: StripeConnection;
  plans?: PlanList;
  customers?: MarginSnapshot[];
  firstCall?: boolean;
  mode?: SetupStatus["mode"];
  keys?: { id: number; name: string; created_at: string; revoked_at: string | null; is_active: boolean }[];
};

function routes(world: World = {}, extra: Record<string, Route> = {}): Record<string, Route> {
  return {
    [ME]: { body: world.me ?? OWNER },
    [CONNECTION]: { body: world.connection ?? NOT_CONNECTED },
    [PLANS]: { body: world.plans ?? NO_PLANS },
    [MARGIN]: { body: marginList(world.customers ?? []) },
    [STATUS]: { body: status(world.firstCall ?? false, world.mode ?? "shadow") },
    [KEYS]: { body: { items: world.keys ?? [] } },
    [INVOICES]: { body: { items: [], held_count: 0 } },
    ...extra,
  };
}

function renderOnboarding() {
  return render(
    <ToastProvider>
      <OnboardingPage />
    </ToastProvider>,
  );
}

/** The step's header button: "{title}, {Done | Current step | Not started}". */
const stepButton = (title: string) => screen.getByRole("button", { name: new RegExp(`^${title}, (Done|Current step|Not started)$`) });
const isOpen = (title: string) => stepButton(title).getAttribute("aria-expanded") === "true";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  nav.push.mockReset();
  nav.replace.mockReset();
  nav.pathname = "/dashboard/onboarding";
  delete (navigator as { clipboard?: unknown }).clipboard;
});

// --- onboardingState --------------------------------------------------------------------------------------

describe("onboardingState", () => {
  const input = (over: Partial<Parameters<typeof onboardingState>[0]> = {}) => ({
    me: OWNER,
    connection: NOT_CONNECTED,
    plans: NO_PLANS,
    customers: 0,
    status: status(false),
    ...over,
  });

  it("starts at step 1 with nothing done", () => {
    expect(onboardingState(input())).toEqual({ current: 1, done: [false, false, false, false, false], complete: false });
  });

  it("step 1 is done once Stripe is connected", () => {
    expect(onboardingState(input({ connection: CONNECTED }))).toEqual({
      current: 2,
      done: [true, false, false, false, false],
      complete: false,
    });
  });

  it("step 2 is done with at least one plan", () => {
    const s = onboardingState(input({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]) }));
    expect(s.done).toEqual([true, true, false, false, false]);
    expect(s.current).toBe(3);
  });

  it("step 3 is done with at least one customer", () => {
    const s = onboardingState(input({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: 1 }));
    expect(s.done).toEqual([true, true, true, false, false]);
    expect(s.current).toBe(4);
    expect(s.complete).toBe(false);
  });

  it("step 4 is done on the first usage event, which completes onboarding (step 5 stays optional)", () => {
    const s = onboardingState(
      input({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: 1, status: status(true) }),
    );
    expect(s).toEqual({ current: 5, done: [true, true, true, true, false], complete: true });
  });

  it("step 5 is done in Enforce", () => {
    const s = onboardingState(
      input({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: 2, status: status(true, "enforce") }),
    );
    expect(s).toEqual({ current: 5, done: [true, true, true, true, true], complete: true });
  });

  it("the current step is the first unfinished one, even when a later one is done", () => {
    const s = onboardingState(input({ connection: CONNECTED, customers: 1, status: status(true) }));
    expect(s.done).toEqual([true, false, true, true, false]);
    expect(s.current).toBe(2);
    expect(s.complete).toBe(false);
  });

  it("a seeded workspace counts as connected (it runs on the platform key)", () => {
    const seeded: Me = { ...OWNER, tenant: AURVA };
    expect(onboardingState(input({ me: seeded })).done[0]).toBe(true);
  });
});

// --- usageSnippets ----------------------------------------------------------------------------------------

describe("usageSnippets", () => {
  /** Growth: one tier at $0.002 per 1K tokens, no platform fee. */
  const FIRST_PLAN = { tiers: [{ up_to: null, unit_amount_micros: 2_000 }] };
  const tokens = unitView("tokens");
  const RUN_ID_SH = `"event_id":"evt_'"$(date +%s)"'_'"$RANDOM"'"`;
  const RUN_AT_SH = `"occurred_at":"'"$(date -u +%Y-%m-%dT%H:%M:%SZ)"'"`;

  /** What the shell sends: the -d argument with its run-time substitutions filled in, parsed as JSON. */
  function curlBody(curl: string): unknown {
    const arg = curl.slice(curl.indexOf("-d '") + 3).trim();
    const filled = arg
      .replace(`'"$(date +%s)"'_'"$RANDOM"'`, "1766138400_4242")
      .replace(`'"$(date -u +%Y-%m-%dT%H:%M:%SZ)"'`, "2026-12-19T10:00:00Z")
      .replace(/'\\''/g, "'");
    expect(filled.startsWith("'") && filled.endsWith("'")).toBe(true);
    return JSON.parse(filled.slice(1, -1));
  }

  it("generates cURL, Python and Node for the tenant's unit, shaped like POST /api/v1/usage", () => {
    const snippets = usageSnippets({ view: tokens, customerRef: "acme_c1", plan: FIRST_PLAN });
    expect(snippets.map((s) => s.label)).toEqual(["cURL", "Python", "Node"]);
    const [curl, python, node] = snippets.map((s) => s.code);
    expect(curl).toContain("curl -X POST http://localhost:8000/api/v1/usage");
    expect(curlBody(curl)).toEqual({
      events: [
        {
          event_id: "evt_1766138400_4242",
          customer: "acme_c1",
          occurred_at: "2026-12-19T10:00:00Z",
          quantity: 40000,
          costs: { llm: "0.0476", embedding: "0.0084" },
        },
      ],
    });
    expect(python).toContain("mp.record_usage(");
    expect(python).toContain('"customer": "acme_c1"');
    expect(python).toContain('"quantity": 40000,  # tokens');
    expect(node).toContain("await mp.recordUsage(");
    expect(node).toContain('customer: "acme_c1"');
    expect(node).toContain("quantity: 40000, // tokens");
  });

  it("S-12: costs are about 70% of what the quantity costs at the first tier price, split llm 85% / embedding 15%", () => {
    // 40,000 tokens at $0.002/1K = $0.08 → cost $0.056 = llm $0.0476 + embedding $0.0084.
    const [curl, python, node] = usageSnippets({ view: tokens, customerRef: "c1", plan: FIRST_PLAN }).map((s) => s.code);
    expect(curl).toContain('"costs":{"llm":"0.0476","embedding":"0.0084"}');
    expect(python).toContain('"costs": {"llm": "0.0476", "embedding": "0.0084"},');
    expect(node).toContain('costs: { llm: "0.0476", embedding: "0.0084" },');
    // Another first price: $0.003/1K → $0.12 → $0.084 = $0.0714 + $0.0126.
    const other = usageSnippets({ view: tokens, customerRef: "c1", plan: { tiers: [{ up_to: 1_000_000, unit_amount_micros: 3_000 }, { up_to: null, unit_amount_micros: 1_000 }] } });
    expect(other[0].code).toContain('"costs":{"llm":"0.0714","embedding":"0.0126"}');
  });

  it("S-12: a free first tier prices the costs at the first paid tier; no plan yet still sends two components", () => {
    const free = usageSnippets({ view: tokens, customerRef: "c1", plan: { tiers: [{ up_to: 10_000, unit_amount_micros: 0 }, { up_to: null, unit_amount_micros: 2_000 }] } });
    expect(free[0].code).toContain('"costs":{"llm":"0.0476","embedding":"0.0084"}');
    const none = curlBody(usageSnippets({ view: tokens, customerRef: "c1" })[0].code) as { events: { costs: Record<string, string> }[] };
    expect(Object.keys(none.events[0].costs)).toEqual(["llm", "embedding"]);
    for (const usd of Object.values(none.events[0].costs)) expect(usd).toMatch(/^\d+(\.\d{1,6})?$/);
  });

  it("sends seconds for minutes and a typical count for requests and custom units, each with costs from the plan", () => {
    const python = (view: ReturnType<typeof unitView>, plan?: { tiers: { up_to: number | null; unit_amount_micros: number }[] }) =>
      usageSnippets({ view, customerRef: "c1", plan })[1].code;
    // 61 s bill 2 minutes; at $0.10/min that's $0.20 → cost $0.14 = $0.119 + $0.021.
    const minutes = python(unitView("minutes"), { tiers: [{ up_to: null, unit_amount_micros: 100_000 }] });
    expect(minutes).toContain('"quantity": 61,  # seconds');
    expect(minutes).toContain('"costs": {"llm": "0.119", "embedding": "0.021"}');
    // 10,000 requests at $0.001 = $10 → $7 = $5.95 + $1.05.
    const requests = python(unitView("requests"), { tiers: [{ up_to: null, unit_amount_micros: 1_000 }] });
    expect(requests).toContain('"quantity": 10000,  # requests');
    expect(requests).toContain('"costs": {"llm": "5.95", "embedding": "1.05"}');
    expect(python(unitView("custom", "page"))).toContain('"quantity": 100,  # pages');
  });

  it("puts a fresh key in every snippet when one was just created, and the placeholder otherwise", () => {
    const withKey = usageSnippets({ view: tokens, customerRef: "c1", apiKey: "mp_live_abc123" });
    for (const s of withKey) expect(s.code).toContain("mp_live_abc123");
    const without = usageSnippets({ view: tokens, customerRef: "c1" });
    expect(without[0].code).toContain('-H "X-API-Key: $MARGINPULSE_API_KEY"');
    expect(without[1].code).toContain('MarginPulse("mp_live_...", base_url="http://localhost:8000")');
  });

  it("I-2: computes event_id and occurred_at when the snippet runs, so a re-run is new usage in the current period", () => {
    const [curl, python, node] = usageSnippets({ view: tokens, customerRef: "c1", plan: FIRST_PLAN }).map((s) => s.code);
    expect(curl).toContain(RUN_ID_SH);
    expect(curl).toContain(RUN_AT_SH);
    expect(python).toContain("import random, time");
    expect(python).toContain("from datetime import datetime, timezone");
    expect(python).toContain('"event_id": f"evt_{int(time.time())}_{random.randint(1000, 9999)}",');
    expect(python).toContain('"occurred_at": datetime.now(timezone.utc).isoformat(),');
    expect(node).toContain("event_id: `evt_${Date.now()}_${Math.floor(Math.random() * 10000)}`,");
    expect(node).toContain("occurred_at: new Date().toISOString(),");
    // No literal id or timestamp is frozen into any snippet.
    for (const code of [curl, python, node]) {
      expect(code).not.toMatch(/"?event_id"?: ?"ev_/);
      expect(code).not.toMatch(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/);
    }
  });

  it("escapes the customer reference for the shell and for code", () => {
    const [curl, python] = usageSnippets({ view: tokens, customerRef: `o'brien "co"` }).map((s) => s.code);
    expect(curl).toContain(`"customer":"o'\\''brien \\"co\\""`);
    expect(python).toContain(`"customer": "o'brien \\"co\\""`);
    expect((curlBody(curl) as { events: { customer: string }[] }).events[0].customer).toBe(`o'brien "co"`);
  });

  it("stays consistent with the record_usage section of sdk/README.md", () => {
    const readme = readFileSync(resolve(__dirname, "../../../../../../sdk/README.md"), "utf8").replace(/\r\n/g, "\n");
    const [curl, python, node] = usageSnippets({ view: tokens, customerRef: "acme_c1" }).map((s) => s.code);
    expect(readme).toContain(curl.split("\n").slice(0, 2).join("\n"));
    expect(readme).toContain("results = mp.record_usage([{");
    expect(python).toContain("results = mp.record_usage([{");
    expect(readme).toContain("const results = await mp.recordUsage([{");
    expect(node).toContain("const results = await mp.recordUsage([{");
    // Same constructor lines as the README's Python and Node sections (Python adds its run-time imports above).
    const lines = python.split("\n");
    const from = lines.indexOf("from marginpulse import MarginPulse");
    expect(from).toBeGreaterThan(0);
    expect(readme).toContain(lines.slice(from, from + 3).join("\n"));
    expect(readme).toContain(node.split("\n").slice(0, 3).join("\n"));
  });
});

// --- screen -----------------------------------------------------------------------------------------------

describe("Onboarding wizard", () => {
  it("opens step 1 while Stripe isn't connected, with a password key field and the restricted-key permissions", async () => {
    mockApi(routes());
    renderOnboarding();

    expect(await screen.findByRole("heading", { level: 1, name: "Get started" })).toBeTruthy();
    await waitFor(() => expect(isOpen("Connect Stripe")).toBe(true));
    for (const title of ["Pick your unit and price", "Add a customer", "Send a first usage event", "Go live"]) {
      expect(isOpen(title)).toBe(false);
    }
    const key = screen.getByLabelText("Stripe test key") as HTMLInputElement;
    expect(key.type).toBe("password");
    expect(key.getAttribute("autocomplete")).toBe("off");
    expect(screen.getByLabelText("Account name (optional)")).toBeTruthy();
    const perms = screen.getByText(/needs these permissions/).closest("details") as HTMLElement;
    for (const name of STRIPE_PERMISSIONS.write) expect(perms.textContent).toContain(name);
    expect(perms.textContent).toContain("Events");
    expect(perms.textContent).toContain("Account (optional)");
    // Status in words, not colour alone.
    expect(stepButton("Connect Stripe").textContent).toContain("Current step");
    expect(stepButton("Go live").textContent).toContain("Not started");
  });

  it("shows the server's sentence for a live key and clears the field", async () => {
    const api = mockApi(routes({}, { [CONNECT]: apiError(400, "MarginPulse only accepts test-mode keys.") }));
    renderOnboarding();

    const key = (await screen.findByLabelText("Stripe test key")) as HTMLInputElement;
    fireEvent.change(key, { target: { value: "sk_live_x" } });
    fireEvent.click(screen.getByRole("button", { name: "Connect Stripe" }));

    const alert = await screen.findByText("MarginPulse only accepts test-mode keys.");
    expect(alert.closest('[role="alert"]')).toBeTruthy();
    expect(callsTo(api, CONNECT)).toEqual([{ api_key: "sk_live_x" }]);
    expect((screen.getByLabelText("Stripe test key") as HTMLInputElement).value).toBe("");
    expect(screen.getByLabelText("Stripe test key").getAttribute("aria-invalid")).toBe("true");
  });

  it("asks for a key before sending anything", async () => {
    const api = mockApi(routes());
    renderOnboarding();

    await screen.findByLabelText("Stripe test key");
    fireEvent.click(screen.getByRole("button", { name: "Connect Stripe" }));
    expect(await screen.findByText("Paste your Stripe test key.")).toBeTruthy();
    expect(callsTo(api, CONNECT)).toEqual([]);
  });

  it("connects, shows Connected to {account} and opens step 2; the key is never kept", async () => {
    let connection = NOT_CONNECTED;
    const api = mockApi(
      routes({}, {
        [CONNECTION]: () => ({ body: connection }),
        [CONNECT]: () => {
          connection = CONNECTED;
          return { body: { account_id: "acct_1Acme", account_name: "Acme Legal", connected_at: "2026-12-11T10:00:00Z" } };
        },
      }),
    );
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    renderOnboarding();

    const key = (await screen.findByLabelText("Stripe test key")) as HTMLInputElement;
    fireEvent.change(key, { target: { value: "rk_test_abcdefghijkl" } });
    fireEvent.change(screen.getByLabelText("Account name (optional)"), { target: { value: "Acme Legal" } });
    fireEvent.click(screen.getByRole("button", { name: "Connect Stripe" }));

    expect(await screen.findByText("Connected to Acme Legal")).toBeTruthy();
    expect(callsTo(api, CONNECT)).toEqual([{ api_key: "rk_test_abcdefghijkl", account_label: "Acme Legal" }]);
    await waitFor(() => expect(isOpen("Pick your unit and price")).toBe(true));
    expect(isOpen("Connect Stripe")).toBe(false);
    expect(stepButton("Connect Stripe").textContent).toContain("Done");
    expect(screen.queryByLabelText("Stripe test key")).toBeNull();
    expect(setItem).not.toHaveBeenCalled();
    expect(document.body.innerHTML).not.toContain("rk_test_abcdefghijkl");
  });

  it("a deal-desk user who opens the page directly gets a finance-admin note and no polls", async () => {
    const api = mockApi(routes({ me: SALES }));
    renderOnboarding();

    expect(await screen.findByText(/Only finance admins can connect Stripe/)).toBeTruthy();
    await flush();
    expect(screen.queryByLabelText("Stripe test key")).toBeNull();
    for (const key of [CONNECTION, PLANS, MARGIN, STATUS]) expect(callsTo(api, key)).toEqual([]);
  });

  it("builds the first plan in tokens with the live example and POSTs the unit", async () => {
    let plans = NO_PLANS;
    const created: Plan = { ...STARTER_CARD, name: "Growth", plan_key: "growth" };
    const api = mockApi(
      routes({ connection: CONNECTED }, {
        [PLANS]: () => ({ body: plans }),
        [CREATE_PLAN]: () => {
          plans = tokenPlans([created]);
          return { status: 201, body: created };
        },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Pick your unit and price")).toBe(true));
    fireEvent.change(screen.getByLabelText("Plan name"), { target: { value: "Growth" } });
    fireEvent.click(screen.getByRole("radio", { name: "Tokens" }));
    fireEvent.change(screen.getByLabelText("Price per 1K tokens"), { target: { value: "0.002" } });
    expect(screen.getByText("40,000 tokens → $0.08")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Create plan" }));
    await waitFor(() => expect(callsTo(api, CREATE_PLAN)).toHaveLength(1));
    expect(callsTo(api, CREATE_PLAN)[0]).toMatchObject({
      name: "Growth",
      unit: "tokens",
      platform_fee_cents: 0,
      tiers: [{ up_to_display: null, unit_amount_micros: 2_000 }],
      collection: { method: "charge_automatically", days_until_due: null },
    });
    await waitFor(() => expect(isOpen("Add a customer")).toBe(true));
    expect(screen.getByText(/Growth: every token @ \$0\.002\/1K tokens/)).toBeTruthy();
  });

  it("adds a net-30 customer with the plan key, US prefilled and the billing-country hint", async () => {
    let customers: MarginSnapshot[] = [];
    const api = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]) }, {
        [MARGIN]: () => ({ body: marginList(customers) }),
        [ADD_CUSTOMER]: (body) => {
          customers = [ACME_C1];
          return {
            status: 201,
            body: {
              id: "ec_acme_c1",
              external_ref: (body as { external_ref: string }).external_ref,
              name: "Contoso Law",
              plan_key: "growth",
              stripe_customer_id: "cus_1",
              stripe_subscription_id: "sub_1",
              collection: { method: "send_invoice", days_until_due: 30 },
            },
          };
        },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Add a customer")).toBe(true));
    expect(screen.queryByRole("button", { name: "Create Checkout link" })).toBeNull();
    const country = screen.getByLabelText("Country") as HTMLInputElement;
    expect(country.value).toBe("US");
    const hintIds = (country.getAttribute("aria-describedby") ?? "").split(" ");
    const hints = hintIds.map((id) => document.getElementById(id)?.textContent ?? "").join(" ");
    expect(hints).toContain(
      "Use the customer's billing country — Indian Stripe accounts can only bill customers outside India (e.g. US, GB).",
    );
    expect(country.getAttribute("aria-invalid")).toBeNull();

    fireEvent.change(screen.getByLabelText("Customer name"), { target: { value: "Contoso Law" } });
    fireEvent.change(screen.getByLabelText("Billing email"), { target: { value: "ap@contoso.example" } });
    fireEvent.change(screen.getByLabelText("Your reference"), { target: { value: "acme_c1" } });
    fireEvent.click(screen.getByRole("button", { name: "Add customer" }));

    await waitFor(() => expect(callsTo(api, ADD_CUSTOMER)).toHaveLength(1));
    expect(callsTo(api, ADD_CUSTOMER)[0]).toEqual({
      name: "Contoso Law",
      email: "ap@contoso.example",
      country: "US",
      external_ref: "acme_c1",
      plan_key: "growth",
    });
    await waitFor(() => expect(isOpen("Send a first usage event")).toBe(true));
    expect(screen.getByText("First customer: Contoso Law (acme_c1)")).toBeTruthy();
  });

  it("checks the Add customer fields before sending and maps a duplicate reference to its field", async () => {
    const api = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]) }, {
        [ADD_CUSTOMER]: apiError(409, "A customer with this external reference already exists"),
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Add a customer")).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Add customer" }));
    expect(await screen.findByText("Enter the customer's name.")).toBeTruthy();
    expect(screen.getByText("Enter the email Stripe sends invoices to.")).toBeTruthy();
    expect(callsTo(api, ADD_CUSTOMER)).toEqual([]);

    fireEvent.change(screen.getByLabelText("Customer name"), { target: { value: "Contoso Law" } });
    fireEvent.change(screen.getByLabelText("Billing email"), { target: { value: "ap@contoso.example" } });
    fireEvent.change(screen.getByLabelText("Your reference"), { target: { value: "acme_c1" } });
    fireEvent.click(screen.getByRole("button", { name: "Add customer" }));
    expect(await screen.findByText("That customer reference already exists.")).toBeTruthy();
    expect(screen.getByLabelText("Your reference").getAttribute("aria-invalid")).toBe("true");
  });

  it("sends a Checkout link for a card plan with its plan key and keeps the link on the page", async () => {
    const api = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([STARTER_CARD]) }, {
        [CHECKOUT]: { body: { url: "https://checkout.stripe.com/c/pay/cs_test_1" } },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Add a customer")).toBe(true));
    expect(screen.queryByRole("button", { name: "Add customer" })).toBeNull();
    const country = screen.getByLabelText("Country") as HTMLInputElement;
    expect(country.value).toBe("US");
    const hints = (country.getAttribute("aria-describedby") ?? "")
      .split(" ")
      .map((id) => document.getElementById(id)?.textContent ?? "")
      .join(" ");
    expect(hints).toContain("Indian Stripe accounts can only bill customers outside India (e.g. US, GB).");

    // A token company's examples, not Aurva's Harbor Telecare / cc_harbor.
    expect(screen.getByLabelText("Customer name").getAttribute("placeholder")).toBe("Contoso Law");
    expect(screen.getByLabelText("Your reference").getAttribute("placeholder")).toBe("contoso");
    fireEvent.change(screen.getByLabelText("Customer name"), { target: { value: "Contoso Law" } });
    fireEvent.change(screen.getByLabelText("Your reference"), { target: { value: "acme_c1" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Checkout link" }));

    await waitFor(() => expect(callsTo(api, CHECKOUT)).toHaveLength(1));
    expect(callsTo(api, CHECKOUT)[0]).toEqual({ name: "Contoso Law", country: "US", external_ref: "acme_c1", plan_key: "starter" });
    const step = stepButton("Add a customer").closest("li") as HTMLElement;
    const open = await within(step).findByRole("link", { name: /Open Checkout/ });
    expect(open.getAttribute("href")).toBe("https://checkout.stripe.com/c/pay/cs_test_1");
    expect(within(step).getByText(/Waiting for Contoso Law to pay/)).toBeTruthy();
  });

  it("step 4 generates snippets for the first customer in the tenant's unit and offers an API key", async () => {
    const api = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1] }, {
        [CREATE_KEY]: { body: { id: 7, name: "Onboarding", api_key: "mp_live_fresh123", created_at: "2026-12-11T10:00:00Z" } },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Send a first usage event")).toBe(true));
    fireEvent.click(await screen.findByRole("tab", { name: "Python" }));
    const code = () => (screen.getByRole("tabpanel").textContent ?? "");
    expect(code()).toContain("mp.record_usage(");
    expect(code()).toContain('"customer": "acme_c1"');
    expect(code()).toContain('"quantity": 40000');
    // S-12: Growth's $0.002/1K tokens → 40,000 tokens bill $0.08 → costs $0.056 (llm 85%, embedding 15%).
    expect(code()).toContain('"costs": {"llm": "0.0476", "embedding": "0.0084"}');
    expect(code()).toContain("datetime.now(timezone.utc).isoformat()");
    expect(screen.getByText("Waiting for your first usage event…")).toBeTruthy();

    fireEvent.click(await screen.findByRole("button", { name: "Create API key" }));
    await waitFor(() => expect(callsTo(api, CREATE_KEY)).toEqual([{ name: "Onboarding" }]));
    expect(await screen.findByText(/It won't be shown again/)).toBeTruthy();
    expect(code()).toContain('MarginPulse("mp_live_fresh123"');
  });

  it("hides Create API key when the company already has an active one", async () => {
    mockApi(
      routes({
        connection: CONNECTED,
        plans: tokenPlans([GROWTH_NET30]),
        customers: [ACME_C1],
        keys: [{ id: 1, name: "prod", created_at: "2026-12-10T10:00:00Z", revoked_at: null, is_active: true }],
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Send a first usage event")).toBe(true));
    await flush();
    expect(screen.queryByRole("button", { name: "Create API key" })).toBeNull();
    expect(screen.getByText(/You already have an API key/)).toBeTruthy();
  });

  it("polls every 3 s and turns the check green on the first usage event, then opens Go live", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    let firstCall = false;
    mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1] }, {
        [STATUS]: () => ({ body: status(firstCall) }),
      }),
    );
    renderOnboarding();

    expect(await screen.findByText("Waiting for your first usage event…")).toBeTruthy();
    firstCall = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    const done = await screen.findByText("First usage received");
    expect(done.closest('[role="status"]')).toBeTruthy();
    await waitFor(() => expect(isOpen("Go live")).toBe(true));
    expect(screen.getByRole("link", { name: /See your margin on Margin Pulse/ }).getAttribute("href")).toBe("/dashboard");
  });

  it("Go live switches to Enforce with the explanation and Finish goes to Margin Pulse", async () => {
    let mode: SetupStatus["mode"] = "shadow";
    const api = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1], firstCall: true }, {
        [STATUS]: () => ({ body: status(true, mode) }),
        [MODE]: (body) => {
          mode = (body as { mode: SetupStatus["mode"] }).mode;
          return { body: { mode } };
        },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Go live")).toBe(true));
    expect(screen.getByText("Shadow mode: MarginPulse records what it would block or hold, but doesn't stop anything.")).toBeTruthy();
    const enforce = screen.getByRole("radio", { name: /Enforce: block & hold/ });
    await waitFor(() => expect(enforce.getAttribute("aria-disabled")).toBeNull());
    fireEvent.click(enforce);
    await waitFor(() => expect(callsTo(api, MODE)).toEqual([{ mode: "enforce" }]));
    expect(
      await screen.findByText(
        "Enforce: discounts below the floor need an override, and invoices that don't match the usage ledger are held.",
      ),
    ).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Finish" }));
    expect(nav.push).toHaveBeenCalledWith("/dashboard");
  });

  it("keeps a new API key and its snippets when step 4 is collapsed and reopened", async () => {
    mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1] }, {
        [CREATE_KEY]: { body: { id: 7, name: "Onboarding", api_key: "mp_live_fresh123", created_at: "2026-12-11T10:00:00Z" } },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Send a first usage event")).toBe(true));
    fireEvent.click(await screen.findByRole("button", { name: "Create API key" }));
    expect(await screen.findByText("mp_live_fresh123")).toBeTruthy();

    fireEvent.click(stepButton("Send a first usage event")); // collapse
    expect(isOpen("Send a first usage event")).toBe(false);
    fireEvent.click(stepButton("Connect Stripe"));
    expect(isOpen("Connect Stripe")).toBe(true);
    fireEvent.click(stepButton("Send a first usage event")); // reopen
    expect(isOpen("Send a first usage event")).toBe(true);

    expect(await screen.findByText("mp_live_fresh123")).toBeTruthy();
    expect(screen.queryByText(/You already have an API key/)).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Python" }));
    expect(screen.getByRole("tabpanel").textContent).toContain('MarginPulse("mp_live_fresh123"');
  });

  it("keeps a created Checkout link when step 3 is collapsed and reopened", async () => {
    mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([STARTER_CARD]) }, {
        [CHECKOUT]: { body: { url: "https://checkout.stripe.com/c/pay/cs_test_1" } },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Add a customer")).toBe(true));
    fireEvent.change(screen.getByLabelText("Customer name"), { target: { value: "Contoso Law" } });
    fireEvent.change(screen.getByLabelText("Your reference"), { target: { value: "acme_c1" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Checkout link" }));
    await screen.findByText(/Waiting for Contoso Law to pay/);

    fireEvent.click(stepButton("Add a customer"));
    fireEvent.click(stepButton("Add a customer"));
    expect(screen.getByText(/Waiting for Contoso Law to pay/)).toBeTruthy();
    expect(screen.getByRole("link", { name: /Open Checkout/ }).getAttribute("href")).toBe("https://checkout.stripe.com/c/pay/cs_test_1");
  });

  it("marks the current step's header with aria-current=step", async () => {
    mockApi(routes({ connection: CONNECTED }));
    renderOnboarding();

    await waitFor(() => expect(isOpen("Pick your unit and price")).toBe(true));
    expect(stepButton("Pick your unit and price").getAttribute("aria-current")).toBe("step");
    for (const title of ["Connect Stripe", "Add a customer", "Send a first usage event", "Go live"]) {
      expect(stepButton(title).getAttribute("aria-current")).toBeNull();
    }
  });

  it("won't finish before the first usage arrives", async () => {
    mockApi(routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1] }));
    renderOnboarding();

    await waitFor(() => expect(isOpen("Send a first usage event")).toBe(true));
    fireEvent.click(stepButton("Go live"));
    const finish = screen.getByRole("button", { name: "Finish" });
    expect(finish.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Finish steps 1–4 first.")).toBeTruthy();
    fireEvent.click(finish);
    expect(nav.push).not.toHaveBeenCalled();
  });

  it("tells a seeded workspace it's already set up instead of asking for a key", async () => {
    mockApi(routes({ me: { ...OWNER, tenant: AURVA } }));
    renderOnboarding();

    expect(await screen.findByRole("heading", { name: "This workspace is already set up" })).toBeTruthy();
    expect(screen.getByRole("link", { name: /Open Setup/ }).getAttribute("href")).toBe("/dashboard/setup");
    expect(screen.queryByLabelText("Stripe test key")).toBeNull();
  });

  it("says what each later step is waiting for when opened early", async () => {
    mockApi(routes());
    renderOnboarding();

    await waitFor(() => expect(isOpen("Connect Stripe")).toBe(true));
    fireEvent.click(stepButton("Pick your unit and price"));
    expect(isOpen("Pick your unit and price")).toBe(true);
    expect(screen.getByText("Connect Stripe first: MarginPulse creates each plan in your Stripe account.")).toBeTruthy();
    expect(screen.queryByLabelText("Plan name")).toBeNull();
  });
});

// --- polling --------------------------------------------------------------------------------------------

describe("Onboarding status polling", () => {
  const fake = () =>
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  const advance = async (ms: number) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  };

  it("polls /setup/status every 3 s while waiting for the first usage event, and slows to 30 s once it arrives", async () => {
    fake();
    let firstCall = false;
    const api = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1] }, {
        [STATUS]: () => ({ body: status(firstCall) }),
      }),
    );
    renderOnboarding();

    await screen.findByText("Waiting for your first usage event…");
    const start = callsTo(api, STATUS).length;
    await advance(3000);
    expect(callsTo(api, STATUS).length).toBe(start + 1);
    firstCall = true;
    await advance(3000);
    expect(callsTo(api, STATUS).length).toBe(start + 2);
    await screen.findByText("First usage received");

    const done = callsTo(api, STATUS).length;
    await advance(27_000);
    expect(callsTo(api, STATUS).length).toBe(done);
    await advance(3_000);
    expect(callsTo(api, STATUS).length).toBe(done + 1);
  });

  it("doesn't poll /setup/status every 3 s once the first usage arrived, but refreshes once after a mode change", async () => {
    fake();
    let mode: SetupStatus["mode"] = "shadow";
    const api = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1], firstCall: true }, {
        [STATUS]: () => ({ body: status(true, mode) }),
        [MODE]: (body) => {
          mode = (body as { mode: SetupStatus["mode"] }).mode;
          return { body: { mode } };
        },
      }),
    );
    renderOnboarding();

    await waitFor(() => expect(isOpen("Go live")).toBe(true));
    const loaded = callsTo(api, STATUS).length;
    await advance(9000);
    expect(callsTo(api, STATUS).length).toBe(loaded);

    const enforce = screen.getByRole("radio", { name: /Enforce: block & hold/ });
    await waitFor(() => expect(enforce.getAttribute("aria-disabled")).toBeNull());
    fireEvent.click(enforce);
    await waitFor(() => expect(callsTo(api, MODE)).toHaveLength(1));
    await waitFor(() => expect(callsTo(api, STATUS).length).toBe(loaded + 1));
    await advance(9000);
    expect(callsTo(api, STATUS).length).toBe(loaded + 1);
  });

  it("never polls for a seeded workspace", async () => {
    fake();
    const api = mockApi(routes({ me: { ...OWNER, tenant: AURVA } }));
    renderOnboarding();

    await screen.findByRole("heading", { name: "This workspace is already set up" });
    await advance(10_000);
    for (const key of [STATUS, CONNECTION, PLANS, MARGIN]) expect(callsTo(api, key)).toEqual([]);
  });
});

// --- redirect and nav -------------------------------------------------------------------------------------

describe("Onboarding entry points", () => {
  it("Margin Pulse sends a self-serve company that hasn't finished steps 1–4 to onboarding", async () => {
    nav.pathname = "/dashboard";
    mockApi(routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1] }));
    render(
      <ToastProvider>
        <MarginPulsePage />
      </ToastProvider>,
    );
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/dashboard/onboarding"));
  });

  it("Margin Pulse doesn't bounce a deal-desk user, who can't do steps 1–2", async () => {
    nav.pathname = "/dashboard";
    const api = mockApi(routes({ me: SALES }));
    render(
      <ToastProvider>
        <MarginPulsePage />
      </ToastProvider>,
    );
    await waitFor(() => expect(callsTo(api, ME)).toHaveLength(1));
    await flush();
    expect(nav.replace).not.toHaveBeenCalled();
    expect(callsTo(api, STATUS)).toEqual([]);
  });

  it("Margin Pulse stays put once steps 1–4 are done, and for seeded workspaces", async () => {
    nav.pathname = "/dashboard";
    const done = mockApi(
      routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1], firstCall: true }),
    );
    const { unmount } = render(
      <ToastProvider>
        <MarginPulsePage />
      </ToastProvider>,
    );
    await waitFor(() => expect(callsTo(done, STATUS).length).toBeGreaterThan(0));
    await flush();
    expect(nav.replace).not.toHaveBeenCalled();
    unmount();

    const seeded = mockApi(routes({ me: { ...OWNER, tenant: AURVA } }));
    render(
      <ToastProvider>
        <MarginPulsePage />
      </ToastProvider>,
    );
    await waitFor(() => expect(callsTo(seeded, ME)).toHaveLength(1));
    await flush();
    expect(nav.replace).not.toHaveBeenCalled();
    expect(callsTo(seeded, STATUS)).toEqual([]);
  });

  it("the sidebar shows Get started while a self-serve company is onboarding, and not once it's done", async () => {
    nav.pathname = "/dashboard/setup";
    mockApi(routes());
    const { unmount } = render(
      <AppShell user={OWNER} onSignOut={() => undefined}>
        <p>content</p>
      </AppShell>,
    );
    const sidebar = screen.getByRole("navigation", { name: "Main" });
    const link = await within(sidebar).findByRole("link", { name: /Get started/ });
    expect(link.getAttribute("href")).toBe("/dashboard/onboarding");
    unmount();

    const done = mockApi(routes({ connection: CONNECTED, plans: tokenPlans([GROWTH_NET30]), customers: [ACME_C1], firstCall: true }));
    render(
      <AppShell user={OWNER} onSignOut={() => undefined}>
        <p>content</p>
      </AppShell>,
    );
    await waitFor(() => expect(callsTo(done, STATUS).length).toBeGreaterThan(0));
    await flush();
    expect(within(screen.getByRole("navigation", { name: "Main" })).queryByRole("link", { name: /Get started/ })).toBeNull();
  });

  it("names the page Get started in the breadcrumb", async () => {
    nav.pathname = "/dashboard/onboarding";
    mockApi(routes());
    render(
      <AppShell user={OWNER} onSignOut={() => undefined}>
        <p>content</p>
      </AppShell>,
    );
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByText("Get started").getAttribute("aria-current")).toBe("page");
  });
});
