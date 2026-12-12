import { CANCEL_NOTE } from "../../../../components/CancelAtSource";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard/setup",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
}));

import SetupPage from "../page";
import { CUSTOMER_NOTE, SNIPPETS } from "../_setup/snippets";
import { DemoConsole } from "../../../../components/DemoConsole";
import { ToastProvider } from "../../../../components/Toast";
import type { DemoProgress, DemoStripeSyncRow, Me, Plan, PlanList, SetupCheck, SetupStatus } from "../../../../lib/types";
import { bluefin, lantern, marginList, northwind, sequence } from "../../__tests__/fixtures";

// --- API stub keyed by "METHOD /path" ---------------------------------------------------------------------

type Reply = { status?: number; body: unknown };
type Route = Reply | ((body: unknown) => Reply);

const ME = "GET /api/v1/auth/me";
const STATUS = "GET /api/v1/setup/status";
const PLANS = "GET /api/v1/plans";
const MODE = "PUT /api/v1/setup/mode";
const CHECKOUT = "POST /api/v1/setup/checkout-link";
const SYNC_STRIPE = "POST /api/v1/setup/sync-stripe";
const PROGRESS = "GET /api/v1/demo/progress";
const SIMULATE = "POST /api/v1/demo/simulate";
const STRIPE_SYNC = "GET /api/v1/demo/stripe-sync";
const INJECT = "POST /api/v1/demo/inject-duplicate";
const ADVANCE = "POST /api/v1/demo/advance-clock";
const LIST = "GET /api/v1/margin/customers";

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

/** Let pending fetches and state updates settle. */
async function flush() {
  await act(async () => {
    for (let i = 0; i < 20; i++) await Promise.resolve();
  });
}

// --- fixtures ---------------------------------------------------------------------------------------------

const FINANCE: Me = { email: "finance@aurva.example", customer_id: "aurva", role: "finance_admin" };
const SALES: Me = { email: "sales@aurva.example", customer_id: "aurva", role: "deal_desk" };

const CHECKS: SetupCheck[] = [
  { key: "stripe", ok: true, detail: "Test mode · acct_1Q7aUrVx" },
  { key: "meter", ok: true, detail: "Meter voice_minutes connected" },
  { key: "plans", ok: true, detail: "Standard, Premium synced" },
  { key: "first_call", ok: false, detail: "Waiting for your first call…" },
  { key: "webhooks", ok: false, detail: "No Stripe events yet — run make webhooks" },
  { key: "meter_delivery", ok: true, detail: "All usage delivered to Stripe" },
];

function setupStatus(overrides: Partial<SetupStatus> = {}, check: Partial<Record<SetupCheck["key"], Partial<SetupCheck>>> = {}): SetupStatus {
  return {
    checks: CHECKS.map((c) => ({ ...c, ...check[c.key] })),
    mode: "shadow",
    time_to_first_call_seconds: null,
    policy: { floor_bps: 2500, notice_days: 14, default_cost_micros_per_min: 60_000, min_basis_minutes: 500 },
    ...overrides,
  };
}

const PLAN_LIST: PlanList = {
  unit: "minutes",
  unit_label: null,
  per: 1,
  price_suffix: "/min",
  plans: [
    {
      plan_key: "standard",
      name: "Standard",
      version: 1,
      platform_fee_cents: 50_000,
      collection: { method: "charge_automatically", days_until_due: null },
      stripe: { product_id: "prod_standard", platform_price_id: "price_std_fee", metered_price_id: "price_std_usage" },
      tiers: [
        { up_to: 10_000, unit_amount_micros: 120_000 },
        { up_to: 50_000, unit_amount_micros: 100_000 },
        { up_to: null, unit_amount_micros: 90_000 },
      ],
    },
    {
      plan_key: "premium",
      name: "Premium",
      version: 1,
      platform_fee_cents: 50_000,
      collection: { method: "charge_automatically", days_until_due: null },
      stripe: { product_id: "prod_premium", platform_price_id: "price_prem_fee", metered_price_id: "price_prem_usage" },
      tiers: [
        { up_to: 10_000, unit_amount_micros: 180_000 },
        { up_to: 50_000, unit_amount_micros: 160_000 },
        { up_to: null, unit_amount_micros: 140_000 },
      ],
    },
  ],
};

function setupRoutes(overrides: Record<string, Route> = {}): Record<string, Route> {
  return {
    [ME]: { body: FINANCE },
    [STATUS]: { body: setupStatus() },
    [PLANS]: { body: PLAN_LIST },
    ...overrides,
  };
}

function renderSetup() {
  return render(
    <ToastProvider>
      <SetupPage />
    </ToastProvider>,
  );
}

function setClipboard(writeText: (text: string) => Promise<void>) {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  delete (navigator as { clipboard?: unknown }).clipboard;
  window.getSelection()?.removeAllRanges();
});

// --- S6 Setup ---------------------------------------------------------------------------------------------

describe("Setup (S6)", () => {
  it("shows every live check verbatim with an icon and a word, and a spinner while waiting for the first call", async () => {
    mockApi(setupRoutes());
    renderSetup();

    expect(await screen.findByRole("heading", { level: 1, name: "Get MarginPulse running in 4 steps" })).toBeTruthy();
    const waiting = await screen.findByText("Waiting for your first call…");
    expect(waiting.closest("li")?.querySelector(".ic-spin")).toBeTruthy();
    for (const check of CHECKS) expect(screen.getByText(check.detail)).toBeTruthy();

    // ✓ / ✗ always come with words, never colour alone.
    const failed = screen.getByText("No Stripe events yet — run make webhooks").closest("li")!;
    expect(failed.textContent).toContain("Needs attention");
    expect(failed.querySelector("svg")).toBeTruthy();
    const passed = screen.getByText("Meter voice_minutes connected").closest("li")!;
    expect(passed.textContent).toContain("Done");

    expect(screen.getByRole("heading", { name: /^3\. Send your first call, not done yet$/ })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /^1\. Stripe connected, done$/ })).toBeTruthy();
    expect(screen.queryByText(/Time to first call/)).toBeNull();
    expect(screen.getByText("floor 25% · notice 14 days · default cost $0.060/min · min history 500 min")).toBeTruthy();
    // Aurva keeps its call wording and the Harbor Telecare example.
    expect(screen.getByText("Connect Stripe, send call records, then choose how strict MarginPulse should be.")).toBeTruthy();
    expect(screen.getByLabelText("Customer name").getAttribute("placeholder")).toBe("Harbor Telecare");
    expect(screen.getByLabelText("Your reference").getAttribute("placeholder")).toBe("cc_harbor");
  });

  it("shows the first call, the time to first call and a link to Margin Pulse once it arrives", async () => {
    mockApi(
      setupRoutes({
        [STATUS]: {
          body: setupStatus({ time_to_first_call_seconds: 372 }, { first_call: { ok: true, detail: "First call received 12s ago" } }),
        },
      }),
    );
    renderSetup();

    expect(await screen.findByText("First call received 12s ago")).toBeTruthy();
    expect(screen.getByText("Time to first call: 6 min")).toBeTruthy();
    expect(screen.getByRole("link", { name: /See it on Margin Pulse/ }).getAttribute("href")).toBe("/dashboard");
    expect(screen.getByRole("heading", { name: /^3\. Send your first call, done$/ })).toBeTruthy();
    expect(screen.queryByText("Waiting for your first call…")).toBeNull();
  });

  it("shows each plan's tiers and platform fee from /plans", async () => {
    mockApi(setupRoutes());
    renderSetup();

    expect(await screen.findByText("first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090")).toBeTruthy();
    expect(screen.getByText("first 10,000 min @ $0.180 · next 40,000 min @ $0.160 · after that @ $0.140")).toBeTruthy();
    expect(screen.getAllByText("+ $500/month platform fee")).toHaveLength(2);
  });

  it("copies the Python snippet and confirms with Copied", async () => {
    const writeText = vi.fn(async (_text: string) => undefined);
    setClipboard(writeText);
    mockApi(setupRoutes());
    renderSetup();

    await screen.findByText("Waiting for your first call…");
    const tabs = screen.getByRole("tablist", { name: "Snippet language" });
    expect(within(tabs).getAllByRole("tab").map((t) => t.textContent)).toEqual(["cURL", "Python", "Node"]);
    fireEvent.click(within(tabs).getByRole("tab", { name: "Python" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText.mock.calls[0][0]).toContain("mp.record_calls(");
    expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
  });

  it("selects the snippet and says Press ⌘C to copy when the clipboard is blocked", async () => {
    setClipboard(async () => {
      throw new Error("NotAllowedError");
    });
    const execCommand = vi.fn(() => false);
    Object.defineProperty(document, "execCommand", { configurable: true, value: execCommand });
    mockApi(setupRoutes());
    renderSetup();

    await screen.findByText("Waiting for your first call…");
    fireEvent.click(screen.getByRole("tab", { name: "Node" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    expect(await screen.findByRole("button", { name: "Press ⌘C to copy" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Copied" })).toBeNull();
    expect(window.getSelection()?.toString()).toContain("await mp.recordCalls(");
    delete (document as { execCommand?: unknown }).execCommand;
  });

  it("keeps the cURL, Python and Node snippets identical to sdk/README.md", () => {
    const readme = readFileSync(resolve(__dirname, "../../../../../../sdk/README.md"), "utf8").replace(/\r\n/g, "\n");
    expect(SNIPPETS.map((s) => s.label)).toEqual(["cURL", "Python", "Node"]);
    for (const snippet of SNIPPETS) expect(readme).toContain(snippet.code);
    expect(SNIPPETS[1].code).toContain("mp.record_calls(");
    expect(SNIPPETS[2].code).toContain("await mp.recordCalls(");
    // R-53: ingestion matches the customer by its reference, so every snippet sends cc_bluefin, never a display name.
    for (const snippet of SNIPPETS) {
      expect(snippet.code).toContain("cc_bluefin");
      expect(snippet.code).not.toContain("Bluefin Health");
    }
    expect(readme).toContain(CUSTOMER_NOTE);
  });

  it("links a self-serve company to onboarding, and not a seeded workspace", async () => {
    const tenant = {
      id: "acme-legal-x7k2",
      name: "Acme Legal",
      source: "self_serve" as const,
      usage_unit: null,
      unit_label: null,
      per: 1,
      price_suffix: "/min",
      singular: "minute",
      plural: "minutes",
      stripe_connected: false,
      stripe_account_id: null,
      features: { cancel_at_source: false, usage_alerts: false, quotes: false },
    };
    mockApi(setupRoutes({ [ME]: { body: { ...FINANCE, customer_id: tenant.id, tenant } } }));
    const { unmount } = renderSetup();
    const link = await screen.findByRole("link", { name: /Open onboarding/ });
    expect(link.getAttribute("href")).toBe("/dashboard/onboarding");
    unmount();

    const api = mockApi(setupRoutes({ [ME]: { body: { ...FINANCE, tenant: { ...tenant, id: "aurva", source: "seeded" } } } }));
    renderSetup();
    await screen.findByText("Waiting for your first call…");
    await waitFor(() => expect(callsTo(api, ME)).toHaveLength(1));
    await flush();
    expect(screen.queryByRole("link", { name: /Open onboarding/ })).toBeNull();
  });

  it("a self-serve tokens company gets usage-event snippets and unit-aware tiers", async () => {
    const tenant = {
      id: "acme-legal-x7k2", name: "Acme Legal", source: "self_serve" as const, usage_unit: "tokens" as const, unit_label: null,
      per: 1000, price_suffix: "/1K tokens", singular: "token", plural: "tokens", stripe_connected: true, stripe_account_id: null,
      features: { cancel_at_source: false, usage_alerts: false, quotes: false },
    };
    const acme = { ...bluefin, end_customer_id: "ec_acme", external_ref: "cc_acme", name: "Acme Legal" };
    mockApi(
      setupRoutes({
        [ME]: { body: { ...FINANCE, customer_id: tenant.id, tenant } },
        [PLANS]: { body: { ...PLAN_LIST, unit: "tokens", per: 1000, price_suffix: "/1K tokens" } },
        "GET /api/v1/margin/customers": { body: marginList([acme]) },
      }),
    );
    renderSetup();

    await screen.findByText("Waiting for your first usage event…");
    expect(await screen.findByText(/\/api\/v1\/usage/)).toBeTruthy();
    expect(document.body.textContent).toContain("cc_acme");
    expect(document.body.textContent).not.toContain("/api/v1/calls");
    expect(document.body.textContent).toContain("/1K tokens");
    expect(document.body.textContent).toContain("quantity is in tokens");
  });

  it("explains under the snippets that customer is the external_ref, as sdk/README.md does", async () => {
    mockApi(setupRoutes());
    renderSetup();

    await screen.findByText("Waiting for your first call…");
    const note = screen.getByText(/is your reference for the end customer/);
    expect(note.textContent).toBe(CUSTOMER_NOTE.replace(/`/g, ""));
    expect(Array.from(note.querySelectorAll("code")).map((c) => c.textContent)).toEqual(["customer", "external_ref"]);
  });

  it("lets a finance admin switch to Enforce", async () => {
    let mode: SetupStatus["mode"] = "shadow";
    const api = mockApi(
      setupRoutes({
        [STATUS]: () => ({ body: setupStatus({ mode }) }),
        [MODE]: (body) => {
          mode = (body as { mode: SetupStatus["mode"] }).mode;
          return { body: { mode } };
        },
      }),
    );
    renderSetup();

    const enforce = await screen.findByRole("radio", { name: /Enforce: block & hold/ });
    await waitFor(() => expect(enforce.getAttribute("aria-disabled")).toBeNull());
    expect(screen.getByText(/^Currently/).textContent).toBe("Currently Shadow");
    fireEvent.click(enforce);

    await waitFor(() => expect(callsTo(api, MODE)).toEqual([{ mode: "enforce" }]));
    const toasts = document.querySelector(".toasts") as HTMLElement;
    await waitFor(() => expect(toasts.textContent).toContain("Enforcing"));
    await waitFor(() => expect(screen.getByRole("radio", { name: /Enforce: block & hold/ }).getAttribute("aria-checked")).toBe("true"));
    expect(screen.getByText(/^Currently/).textContent).toBe("Currently Enforcing");
    // Aurva keeps the call ledger.
    expect(
      screen.getByText("Enforce: discounts below the floor need an override, and invoices that don't match the call ledger are held."),
    ).toBeTruthy();
    expect(toasts.textContent).toContain("invoices that don't match the call ledger are held.");
  });

  it("R-41: a deal-desk user can't change the mode or import subscriptions", async () => {
    const api = mockApi(setupRoutes({ [ME]: { body: SALES } }));
    renderSetup();

    await screen.findByText("Waiting for your first call…");
    await waitFor(() => expect(callsTo(api, ME)).toHaveLength(1));
    await flush();

    for (const radio of screen.getAllByRole("radio")) expect(radio.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Only finance admins can change the mode.")).toBeTruthy();
    const importBtn = screen.getByRole("button", { name: "Import existing subscriptions" });
    expect(importBtn.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Only finance admins can import subscriptions.")).toBeTruthy();

    fireEvent.click(screen.getByRole("radio", { name: /Enforce: block & hold/ }));
    fireEvent.click(importBtn);
    await flush();
    expect(callsTo(api, MODE)).toHaveLength(0);
    expect(callsTo(api, SYNC_STRIPE)).toHaveLength(0);
  });

  it("imports existing subscriptions for a finance admin", async () => {
    const api = mockApi(setupRoutes({ [SYNC_STRIPE]: { body: { imported: 2 } } }));
    renderSetup();

    const importBtn = await screen.findByRole("button", { name: "Import existing subscriptions" });
    await waitFor(() => expect(importBtn.getAttribute("aria-disabled")).toBeNull());
    fireEvent.click(importBtn);

    await waitFor(() => expect(callsTo(api, SYNC_STRIPE)).toHaveLength(1));
    const toasts = document.querySelector(".toasts")!;
    await waitFor(() => expect(toasts.textContent).toContain("Subscriptions imported"));
    expect(toasts.textContent).toContain("2 subscriptions linked to contact centers.");
  });

  it("creates a Checkout link and offers to open it in a new tab", async () => {
    const url = "https://checkout.stripe.com/c/pay/cs_test_a1B2c3";
    const api = mockApi(setupRoutes({ [CHECKOUT]: { body: { url } } }));
    renderSetup();

    await screen.findByText("Waiting for your first call…");
    fireEvent.change(screen.getByLabelText("Customer name"), { target: { value: "Harbor Telecare" } });
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "gb" } });
    fireEvent.change(screen.getByLabelText("Your reference"), { target: { value: "cc_harbor" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Checkout link" }));

    await waitFor(() =>
      expect(callsTo(api, CHECKOUT)).toEqual([{ name: "Harbor Telecare", country: "GB", external_ref: "cc_harbor" }]),
    );
    const toasts = document.querySelector(".toasts") as HTMLElement;
    await waitFor(() => expect(toasts.textContent).toContain("Checkout link created"));
    expect(toasts.textContent).toContain(url);
    const open = within(toasts).getByRole("link", { name: /Open/ });
    expect(open.getAttribute("href")).toBe(url);
    expect(open.getAttribute("target")).toBe("_blank");
    expect(open.getAttribute("rel")).toContain("noopener");
  });

  it("checks the Checkout form before sending it", async () => {
    const api = mockApi(setupRoutes());
    renderSetup();

    await screen.findByText("Waiting for your first call…");
    fireEvent.change(screen.getByLabelText("Customer name"), { target: { value: "Harbor Telecare" } });
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "United Kingdom" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Checkout link" }));
    await flush();

    expect(callsTo(api, CHECKOUT)).toHaveLength(0);
    expect(screen.getByText("Use the two-letter country code, e.g. US or GB.")).toBeTruthy();
    expect(screen.getByText("Enter your reference for this customer.")).toBeTruthy();
  });

  it("explains a duplicate customer reference (409) and shows Stripe's failure (502) as the backend says it", async () => {
    const replies = [
      { status: 409, body: { error: { code: "conflict", message: "A customer with this external reference already exists" } } },
      { status: 502, body: { error: { code: "bad_gateway", message: "Stripe could not create the Checkout session" } } },
    ];
    let n = 0;
    mockApi(setupRoutes({ [CHECKOUT]: () => replies[Math.min(n++, replies.length - 1)] }));
    renderSetup();

    await screen.findByText("Waiting for your first call…");
    fireEvent.change(screen.getByLabelText("Customer name"), { target: { value: "Bluefin Health" } });
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "US" } });
    fireEvent.change(screen.getByLabelText("Your reference"), { target: { value: "cc_bluefin" } });
    const create = screen.getByRole("button", { name: "Create Checkout link" });

    fireEvent.click(create);
    expect(await screen.findByText("That customer reference already exists.")).toBeTruthy();
    expect(screen.getByLabelText("Your reference").getAttribute("aria-invalid")).toBe("true");

    fireEvent.click(create);
    expect(await screen.findByText("Stripe could not create the Checkout session")).toBeTruthy();
    expect(screen.queryByText("That customer reference already exists.")).toBeNull();
  });
});

// --- S7 Demo console --------------------------------------------------------------------------------------

const IDLE: DemoProgress = { running: false, calls_done: 0, calls_total: 0, error: null };
const DONE: DemoProgress = { running: false, calls_done: 31_600, calls_total: 31_600, error: null };
// Noon UTC, so the calendar day is the same in every test-runner time zone from UTC−11 to UTC+11.
const JAN_10_2027 = 1799582400;

/** A stripe-sync row as backend/app/demo.py `stripe_sync` builds it: ok = stripe == ledger + injected and nothing pending. */
function row(name: string, ref: string, ledger: number, stripe: number, pending = 0, injected = 0): DemoStripeSyncRow {
  return {
    external_ref: ref,
    name,
    ledger_minutes: ledger,
    stripe_minutes: stripe,
    pending_minutes: pending,
    injected_minutes: injected,
    ok: stripe === ledger + injected && pending === 0,
  };
}
const BLUEFIN_OK = row("Bluefin Health", "cc_bluefin", 40_120, 40_120);
const LANTERN_OK = row("Lantern Retail", "cc_lantern", 60_050, 60_050);
const LANTERN_WAITING = row("Lantern Retail", "cc_lantern", 60_050, 59_800, 250);
const NORTHWIND_OK = row("Northwind Insurance", "cc_northwind", 18_010, 18_010);

function renderConsole() {
  return render(
    <ToastProvider>
      <DemoConsole />
    </ToastProvider>,
  );
}

const button = (name: RegExp) => screen.getByRole("button", { name });
const STREAM = /Stream a month of calls/;
const CHECK = /Check Stripe has every minute/;
const INJECT_BTN = /Inject 20 duplicate minutes/;
const ADVANCE_BTN = /Advance clock to period end/;
const ADVANCE_HINT = "Disabled until step 2 shows a ✓ for every customer.";

describe("Demo console (S7)", () => {
  it("keeps Advance clock disabled until every Stripe row is ok", async () => {
    const api = mockApi({
      [PROGRESS]: { body: DONE },
      [STRIPE_SYNC]: sequence([{ customers: [BLUEFIN_OK, LANTERN_WAITING] }, { customers: [BLUEFIN_OK, LANTERN_OK] }]),
      [ADVANCE]: { body: { advanced_to: JAN_10_2027 } },
    });
    renderConsole();
    await flush();

    expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText(ADVANCE_HINT)).toBeTruthy();

    fireEvent.click(button(CHECK));
    const table = await screen.findByRole("table", { name: "Stripe meter totals vs call ledger" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0].textContent).toContain("Bluefin Health");
    expect(rows[0].textContent).toContain("40,120");
    expect(rows[0].textContent).toContain("Match");
    expect(rows[1].textContent).toContain("Waiting");
    expect(rows[1].textContent).toContain("250 min on the way");
    expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText(ADVANCE_HINT)).toBeTruthy();

    fireEvent.click(button(ADVANCE_BTN));
    await flush();
    expect(callsTo(api, ADVANCE)).toHaveLength(0);

    fireEvent.click(button(CHECK));
    await waitFor(() => expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBeNull());
    expect(screen.queryByText(ADVANCE_HINT)).toBeNull();

    fireEvent.click(button(ADVANCE_BTN));
    expect(await screen.findByText(/Clock at Jan 10, 2027/)).toBeTruthy();
    expect(callsTo(api, ADVANCE)).toHaveLength(1);
    expect(screen.getByRole("link", { name: "Open Invoices" }).getAttribute("href")).toBe("/dashboard/invoices");
  });

  it("enables Advance clock as soon as every row is ok", async () => {
    mockApi({
      [PROGRESS]: { body: DONE },
      [STRIPE_SYNC]: { body: { customers: [BLUEFIN_OK, LANTERN_OK, NORTHWIND_OK] } },
    });
    renderConsole();
    await flush();

    fireEvent.click(button(CHECK));
    await waitFor(() => expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBeNull());
    expect(screen.getByText("Stripe has every minute. You can advance the clock.")).toBeTruthy();
  });

  it("shows the runbook hint for a missed webhook under step 4 (R-50)", async () => {
    mockApi({ [PROGRESS]: { body: IDLE } });
    renderConsole();
    await flush();

    const note = screen.getByText(/If an invoice stays 'Verifying'/);
    expect(note.textContent).toBe(
      "If an invoice stays 'Verifying', a webhook was missed — run stripe events resend <id> or reset the demo.",
    );
    expect(note.querySelector("code")?.textContent).toBe("stripe events resend <id>");
  });

  it("streams a month of calls, polling progress every second while it runs", async () => {
    vi.useFakeTimers();
    const api = mockApi({
      [PROGRESS]: sequence([IDLE, { running: true, calls_done: 21_400, calls_total: 31_600, error: null }, DONE]),
      [SIMULATE]: { body: { running: true, calls_done: 0, calls_total: 0, error: null } },
    });
    renderConsole();
    await flush();
    expect(callsTo(api, PROGRESS)).toHaveLength(1);

    fireEvent.click(button(STREAM));
    await flush();
    expect(callsTo(api, SIMULATE)).toHaveLength(1);
    expect(button(STREAM).getAttribute("aria-disabled")).toBe("true");
    // Stripe checks wait for the stream.
    expect(button(CHECK).getAttribute("aria-disabled")).toBe("true");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    await flush();
    expect(callsTo(api, PROGRESS)).toHaveLength(2);
    const bar = screen.getByRole("progressbar", { name: "Calls streamed" });
    expect(bar.getAttribute("aria-valuenow")).toBe("68");
    expect(screen.getByText("21,400 / 31,600 calls")).toBeTruthy();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    await flush();
    expect(callsTo(api, PROGRESS)).toHaveLength(3);
    expect(screen.getByText("31,600 / 31,600 calls")).toBeTruthy();
    expect(button(CHECK).getAttribute("aria-disabled")).toBeNull();

    // Finished: no more polling.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    await flush();
    expect(callsTo(api, PROGRESS)).toHaveLength(3);
  });

  it("shows the simulation's error", async () => {
    mockApi({ [PROGRESS]: { body: { ...IDLE, error: "Billing period for cc_bluefin hasn't started yet" } } });
    renderConsole();

    expect(await screen.findByText("Billing period for cc_bluefin hasn't started yet")).toBeTruthy();
  });

  it("injects 20 duplicate minutes on Bluefin, found by its cc_bluefin reference", async () => {
    const api = mockApi({
      [PROGRESS]: { body: DONE },
      [LIST]: { body: marginList([lantern, bluefin, northwind]) },
      [STRIPE_SYNC]: { body: { customers: [BLUEFIN_OK, LANTERN_OK, NORTHWIND_OK] } },
      [INJECT]: { body: { identifier: "mp-inject-1", minutes: 20 } },
    });
    renderConsole();
    await flush();

    const inject = button(INJECT_BTN);
    expect(inject.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(inject);

    expect(await screen.findByText(/Sent 20 duplicate minutes to Stripe for Bluefin Health/)).toBeTruthy();
    expect(callsTo(api, INJECT)).toEqual([{ end_customer_id: "ec_bluefin", minutes: 20 }]);
    expect(button(INJECT_BTN).getAttribute("aria-disabled")).toBe("true");
  });

  it("needs a streamed month before it injects", async () => {
    mockApi({ [PROGRESS]: { body: IDLE } });
    renderConsole();
    await flush();

    expect(button(INJECT_BTN).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Stream calls first.")).toBeTruthy();
  });

  it("R-53: a reload after the injection keeps Advance enabled and shows the injected minutes from the backend", async () => {
    // A fresh render: this page session injected nothing, the backend explains Bluefin's 20 extra minutes.
    mockApi({
      [PROGRESS]: { body: DONE },
      [STRIPE_SYNC]: {
        body: { customers: [row("Bluefin Health", "cc_bluefin", 40_120, 40_140, 0, 20), LANTERN_OK, NORTHWIND_OK] },
      },
    });
    renderConsole();
    await flush();

    fireEvent.click(button(CHECK));
    const table = await screen.findByRole("table", { name: "Stripe meter totals vs call ledger" });
    const bluefinRow = within(table).getAllByRole("row")[1];
    expect(bluefinRow.textContent).toContain("+20 injected");
    expect(bluefinRow.textContent).toContain("Stripe 40,140 = ledger 40,120 + 20 injected");
    await waitFor(() => expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBeNull());
    expect(screen.queryByText(ADVANCE_HINT)).toBeNull();
    expect(screen.getByText("Stripe has every ledger minute, plus the injected duplicates. You can advance the clock.")).toBeTruthy();
  });

  it("R-53: gates Advance on the backend's ok only, not on the minutes this page injected", async () => {
    // Stripe is 20 over the ledger, but the backend doesn't account for them (ok: false), e.g. outside the window.
    const api = mockApi({
      [PROGRESS]: { body: DONE },
      [LIST]: { body: marginList([bluefin, lantern, northwind]) },
      [INJECT]: { body: { identifier: "mp-inject-1", minutes: 20 } },
      [STRIPE_SYNC]: { body: { customers: [row("Bluefin Health", "cc_bluefin", 40_120, 40_140), LANTERN_OK, NORTHWIND_OK] } },
      [ADVANCE]: { body: { advanced_to: JAN_10_2027 } },
    });
    renderConsole();
    await flush();

    fireEvent.click(button(INJECT_BTN));
    await screen.findByText(/Sent 20 duplicate minutes/);
    fireEvent.click(button(CHECK));

    const table = await screen.findByRole("table", { name: "Stripe meter totals vs call ledger" });
    expect(within(table).getAllByRole("row")[1].textContent).toContain("Waiting");
    expect(within(table).getAllByRole("row")[1].textContent).not.toContain("injected");
    expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Check Stripe again first: it can take up to a minute to count the duplicate minutes.")).toBeTruthy();
    fireEvent.click(button(ADVANCE_BTN));
    await flush();
    expect(callsTo(api, ADVANCE)).toHaveLength(0);
  });

  it("C1: a new injection needs a fresh Check before Advance — the earlier all-✓ no longer counts", async () => {
    const injectedRow = (stripe: number) => row("Bluefin Health", "cc_bluefin", 40_120, stripe, 0, 20);
    const api = mockApi({
      [PROGRESS]: { body: DONE },
      [LIST]: { body: marginList([bluefin, lantern, northwind]) },
      [STRIPE_SYNC]: sequence([
        { customers: [BLUEFIN_OK, LANTERN_OK, NORTHWIND_OK] }, // step 2: all ✓
        { customers: [BLUEFIN_OK, LANTERN_OK, NORTHWIND_OK] }, // step 3 asks first: nothing injected yet
        { customers: [injectedRow(40_120), LANTERN_OK, NORTHWIND_OK] }, // Stripe hasn't counted the duplicate yet
        { customers: [injectedRow(40_140), LANTERN_OK, NORTHWIND_OK] }, // now it has
      ]),
      [INJECT]: { body: { identifier: "mp-inject-1", minutes: 20 } },
      [ADVANCE]: { body: { advanced_to: JAN_10_2027 } },
    });
    renderConsole();
    await flush();

    fireEvent.click(button(CHECK));
    await waitFor(() => expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBeNull());

    fireEvent.click(button(INJECT_BTN));
    await screen.findByText(/Sent 20 duplicate minutes/);
    // The pre-injection check no longer applies: no table, no ✓ on step 2, Advance waits for a new check.
    expect(screen.queryByRole("table", { name: "Stripe meter totals vs call ledger" })).toBeNull();
    expect(screen.queryByText("Stripe has every minute. You can advance the clock.")).toBeNull();
    expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBe("true");
    const hint = "Check Stripe again first: it can take up to a minute to count the duplicate minutes.";
    expect(screen.getByText(hint)).toBeTruthy();
    expect(button(ADVANCE_BTN).getAttribute("aria-describedby")).toBe(screen.getByText(hint).id);
    fireEvent.click(button(ADVANCE_BTN));
    await flush();
    expect(callsTo(api, ADVANCE)).toHaveLength(0);

    // Stripe hasn't caught up: still disabled.
    fireEvent.click(button(CHECK));
    const table = await screen.findByRole("table", { name: "Stripe meter totals vs call ledger" });
    expect(within(table).getAllByRole("row")[1].textContent).toContain("Waiting");
    expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText(hint)).toBeTruthy();

    // Stripe == ledger + 20 injected: the backend says ok, Advance opens.
    fireEvent.click(button(CHECK));
    await waitFor(() => expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBeNull());
    expect(screen.getByText("Stripe has every ledger minute, plus the injected duplicates. You can advance the clock.")).toBeTruthy();
    expect(screen.queryByText(hint)).toBeNull();
    fireEvent.click(button(ADVANCE_BTN));
    expect(await screen.findByText(/Clock at Jan 10, 2027/)).toBeTruthy();
    expect(callsTo(api, ADVANCE)).toHaveLength(1);
  });

  it("C1: a failed check before the injection doesn't linger after it", async () => {
    // The first check fails; the injection's own sync call succeeds.
    let syncs = 0;
    mockApi({
      [PROGRESS]: { body: DONE },
      [LIST]: { body: marginList([bluefin, lantern, northwind]) },
      [STRIPE_SYNC]: () =>
        syncs++ === 0
          ? { status: 502, body: { error: { code: "stripe_error", message: "Stripe is unreachable" } } }
          : { body: { customers: [BLUEFIN_OK, LANTERN_OK, NORTHWIND_OK] } },
      [INJECT]: { body: { identifier: "mp-inject-1", minutes: 20 } },
    });
    renderConsole();
    await flush();
    fireEvent.click(button(CHECK));
    expect(await screen.findByText("Stripe is unreachable")).toBeTruthy();

    fireEvent.click(button(INJECT_BTN));
    await screen.findByText(/Sent 20 duplicate minutes/);
    expect(screen.queryByText("Stripe is unreachable")).toBeNull();
  });

  it("R-53: injected minutes Stripe hasn't counted yet keep the row waiting, and say what Stripe should show", async () => {
    mockApi({
      [PROGRESS]: { body: DONE },
      [STRIPE_SYNC]: {
        body: { customers: [row("Bluefin Health", "cc_bluefin", 40_120, 40_120, 0, 20), LANTERN_OK, NORTHWIND_OK] },
      },
    });
    renderConsole();
    await flush();

    fireEvent.click(button(CHECK));
    const table = await screen.findByRole("table", { name: "Stripe meter totals vs call ledger" });
    const bluefinRow = within(table).getAllByRole("row")[1];
    expect(bluefinRow.textContent).toContain("Waiting");
    expect(bluefinRow.textContent).toContain("Stripe should show 40,140 (ledger + 20 injected)");
    expect(button(ADVANCE_BTN).getAttribute("aria-disabled")).toBe("true");
  });

  it("R-53: after a reload, Inject stays done for Bluefin once the check shows its injected minutes", async () => {
    const api = mockApi({
      [PROGRESS]: { body: DONE },
      [LIST]: { body: marginList([bluefin, lantern, northwind]) },
      [STRIPE_SYNC]: {
        body: { customers: [row("Bluefin Health", "cc_bluefin", 40_120, 40_140, 0, 20), LANTERN_OK, NORTHWIND_OK] },
      },
      [INJECT]: { body: { identifier: "mp-inject-2", minutes: 20 } },
    });
    renderConsole();
    await flush();

    fireEvent.click(button(CHECK));
    await screen.findByRole("table", { name: "Stripe meter totals vs call ledger" });
    const inject = button(INJECT_BTN);
    expect(inject.textContent).toBe("Injected");
    expect(inject.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Injected 20 duplicate minutes for Bluefin Health this billing period.")).toBeTruthy();

    fireEvent.click(inject);
    await flush();
    expect(callsTo(api, INJECT)).toHaveLength(0);
  });

  it("R-53: after a reload, Inject asks the backend first and never sends a second batch", async () => {
    const api = mockApi({
      [PROGRESS]: { body: DONE },
      [LIST]: { body: marginList([bluefin, lantern, northwind]) },
      [STRIPE_SYNC]: {
        body: { customers: [row("Bluefin Health", "cc_bluefin", 40_120, 40_140, 0, 20), LANTERN_OK, NORTHWIND_OK] },
      },
      [INJECT]: { body: { identifier: "mp-inject-2", minutes: 20 } },
    });
    renderConsole();
    await flush();

    // No check yet: the console can't know, so the click asks.
    fireEvent.click(button(INJECT_BTN));
    expect(await screen.findByText("Injected 20 duplicate minutes for Bluefin Health this billing period.")).toBeTruthy();
    expect(callsTo(api, INJECT)).toHaveLength(0);
    expect(button(INJECT_BTN).getAttribute("aria-disabled")).toBe("true");
    // Step 2 still waits for its own check.
    expect(screen.queryByRole("table", { name: "Stripe meter totals vs call ledger" })).toBeNull();
  });

  it("onboards a new customer through Checkout from step 5", async () => {
    const url = "https://checkout.stripe.com/c/pay/cs_test_harbor";
    const api = mockApi({ [PROGRESS]: { body: IDLE }, [CHECKOUT]: { body: { url } } });
    renderConsole();
    await flush();

    fireEvent.click(screen.getByRole("button", { name: "Create Checkout link" }));
    await waitFor(() =>
      expect(callsTo(api, CHECKOUT)).toEqual([{ name: "Harbor Telecare", country: "GB", external_ref: "cc_harbor" }]),
    );
    const toasts = document.querySelector(".toasts") as HTMLElement;
    await waitFor(() => expect(within(toasts).getByRole("link", { name: /Open/ }).getAttribute("href")).toBe(url));
  });
});


// --- Team card (Task 14) ----------------------------------------------------------------------------------

const TEAM = "GET /api/v1/team";
const ADD_MEMBER = "POST /api/v1/team";
const MEMBERS = {
  members: [
    { email: "finance@aurva.example", role: "finance_admin", created_at: "2026-12-01T00:00:00" },
    { email: "sales@aurva.example", role: "deal_desk", created_at: "2026-12-02T00:00:00" },
  ],
};

describe("Team card", () => {
  it("lists members with their roles", async () => {
    mockApi(setupRoutes({ [TEAM]: { body: MEMBERS } }));
    renderSetup();
    const card = (await screen.findByRole("heading", { name: "Team" })).closest("section") as HTMLElement;
    await waitFor(() => expect(within(card).getByText("sales@aurva.example")).toBeTruthy());
    expect(within(card).getByText("finance@aurva.example")).toBeTruthy();
    expect(within(card).getByText("Finance admin")).toBeTruthy();
    expect(within(card).getByText("Deal desk")).toBeTruthy();
  });

  it("shows the temporary password once, with Copy and the once-only sentence", async () => {
    const fetchMock = mockApi(
      setupRoutes({
        [TEAM]: { body: MEMBERS },
        [ADD_MEMBER]: { status: 201, body: { email: "ops@acme.example", role: "deal_desk", temporary_password: "Tmp-pass-1234" } },
      }),
    );
    const writeText = vi.fn(async () => undefined);
    setClipboard(writeText);
    renderSetup();
    fireEvent.click(await screen.findByRole("button", { name: "Add teammate" }));
    fireEvent.change(screen.getByLabelText("Teammate email"), { target: { value: "ops@acme.example" } });
    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "deal_desk" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("Tmp-pass-1234")).toBeTruthy();
    expect(screen.getByText("Share this temporary password now. It won't be shown again.")).toBeTruthy();
    expect(callsTo(fetchMock, ADD_MEMBER)).toEqual([{ email: "ops@acme.example", role: "deal_desk" }]);
    const card = screen.getByRole("heading", { name: "Team" }).closest("section") as HTMLElement;
    fireEvent.click(within(card).getByRole("button", { name: "Copy" }));
    await flush();
    expect(writeText).toHaveBeenCalledWith("Tmp-pass-1234");
    expect(window.localStorage.length + window.sessionStorage.length).toBe(0);
  });

  it("gives a deal desk user no Add teammate button", async () => {
    mockApi(setupRoutes({ [ME]: { body: SALES }, [TEAM]: { body: MEMBERS } }));
    renderSetup();
    await waitFor(() => expect(screen.getByText("sales@aurva.example")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Add teammate" })).toBeNull();
    expect(screen.getByText("Only finance admins can add teammates.")).toBeTruthy();
  });

  it("moves focus to Copy after adding a teammate", async () => {
    mockApi(
      setupRoutes({
        [TEAM]: { body: MEMBERS },
        [ADD_MEMBER]: { status: 201, body: { email: "ops@acme.example", role: "deal_desk", temporary_password: "Tmp-pass-1234" } },
      }),
    );
    renderSetup();
    fireEvent.click(await screen.findByRole("button", { name: "Add teammate" }));
    fireEvent.change(screen.getByLabelText("Teammate email"), { target: { value: "ops@acme.example" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await screen.findByText("Tmp-pass-1234");
    const card = screen.getByRole("heading", { name: "Team" }).closest("section") as HTMLElement;
    const copy = within(card).getByRole("button", { name: "Copy" });
    await waitFor(() => expect(document.activeElement).toBe(copy));
  });

  it("links the add error to the email input", async () => {
    mockApi(
      setupRoutes({
        [TEAM]: { body: MEMBERS },
        [ADD_MEMBER]: { status: 409, body: { error: { code: "conflict", message: "exists" } } },
      }),
    );
    renderSetup();
    fireEvent.click(await screen.findByRole("button", { name: "Add teammate" }));
    fireEvent.change(screen.getByLabelText("Teammate email"), { target: { value: "ops@acme.example" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    const card = screen.getByRole("heading", { name: "Team" }).closest("section") as HTMLElement;
    const alert = await within(card).findByRole("alert");
    expect(screen.getByLabelText("Teammate email").getAttribute("aria-describedby")).toBe(alert.id);
  });
});

// --- Cancel at source (Task 20) ---------------------------------------------------------------------------

const CANCEL = "POST /api/v1/usage/cancel-at-source";
const RECONCILE = "GET /api/v1/usage/reconcile";
const NOTE = "Stripe takes about 90 seconds to reflect a cancellation.";

function tenantWith(cancel: boolean, source: "seeded" | "self_serve" = "seeded") {
  return {
    id: "aurva", name: "Aurva", source, usage_unit: null, unit_label: null, per: 1, price_suffix: "/min",
    singular: "minute", plural: "minutes", stripe_connected: true, stripe_account_id: null,
    features: { cancel_at_source: cancel, usage_alerts: false, quotes: false },
  };
}
const meWith = (cancel: boolean, source: "seeded" | "self_serve" = "seeded"): Route => ({
  body: { ...FINANCE, tenant: tenantWith(cancel, source) },
});
const CAN = [{ identifier: "mp-inject-1", units: 20 }];
const injectedRow = (extra: Partial<DemoStripeSyncRow> = {}): DemoStripeSyncRow => ({
  ...row("Bluefin Health", "cc_bluefin", 40_120, 40_140, 0, 20),
  end_customer_id: "ec_bluefin",
  cancellable: CAN,
  cancel_allowed: true,
  ...extra,
});
const CANCEL_BTN = /Cancel at source/;

async function checkedConsole(routes: Record<string, Route>) {
  const api = mockApi({ [PROGRESS]: { body: DONE }, ...routes });
  renderConsole();
  await flush();
  fireEvent.click(button(CHECK));
  await flush();
  return api;
}

describe("Cancel at source", () => {
  it("Demo console: cancels the injected identifier, toasts the 90 s note and re-checks Stripe", async () => {
    let checks = 0;
    const api = await checkedConsole({
      [ME]: meWith(true),
      [STRIPE_SYNC]: () => ({ body: { customers: [checks++ === 0 ? injectedRow() : injectedRow({ cancellable: [], cancel_allowed: false, ok: false })] } }),
      [CANCEL]: { body: { cancelled: ["mp-inject-1"] } },
    });
    fireEvent.click(button(CANCEL_BTN));
    await flush();
    expect(callsTo(api, CANCEL)).toEqual([{ end_customer_id: "ec_bluefin", identifiers: ["mp-inject-1"] }]);
    expect(screen.getByText("Cancelled at Stripe")).toBeTruthy();
    expect(screen.getByText(CANCEL_NOTE)).toBeTruthy();
    expect(callsTo(api, STRIPE_SYNC).length).toBe(2); // re-checked, not assumed
  });

  it("Demo console: a double click sends one cancel", async () => {
    const api = await checkedConsole({
      [ME]: meWith(true),
      [STRIPE_SYNC]: { body: { customers: [injectedRow()] } },
      [CANCEL]: { body: { cancelled: ["mp-inject-1"] } },
    });
    const btn = button(CANCEL_BTN);
    await act(async () => {
      btn.click();
      btn.click();
    });
    await flush();
    expect(callsTo(api, CANCEL)).toHaveLength(1);
  });

  it("Demo console: cancel_allowed=false disables the button and puts the reason in the tooltip", async () => {
    const api = await checkedConsole({
      [ME]: meWith(true),
      [STRIPE_SYNC]: {
        body: { customers: [injectedRow({ cancel_allowed: false, reason: "The period has closed. Use an invoice correction instead." })] },
      },
      [CANCEL]: { body: { cancelled: [] } },
    });
    const btn = button(CANCEL_BTN);
    expect(btn.getAttribute("aria-disabled")).toBe("true");
    expect(btn.getAttribute("title")).toBe("The period has closed. Use an invoice correction instead.");
    fireEvent.click(btn);
    await flush();
    expect(callsTo(api, CANCEL)).toHaveLength(0);
  });

  it("Demo console: no button when the flag is off", async () => {
    await checkedConsole({ [ME]: meWith(false), [STRIPE_SYNC]: { body: { customers: [injectedRow()] } } });
    expect(screen.queryByRole("button", { name: CANCEL_BTN })).toBeNull();
  });

  it("Setup: self-serve Usage reconciliation card cancels a surplus identifier", async () => {
    const rec = {
      customers: [{
        end_customer_id: "ec_acme", external_ref: "cc_acme", name: "Acme Legal", ledger_units: 100, stripe_units: 120,
        pending_units: 0, surplus_units: 20, cancellable: CAN, cancel_allowed: true, reason: null,
      }],
      note: NOTE,
    };
    const api = mockApi(setupRoutes({
      [ME]: meWith(true, "self_serve"),
      [RECONCILE]: { body: rec },
      [CANCEL]: { body: { cancelled: ["mp-inject-1"] } },
    }));
    renderSetup();
    const card = (await screen.findByRole("heading", { name: "Usage reconciliation" })).closest("section") as HTMLElement;
    await within(card).findByText("Acme Legal");
    fireEvent.click(await within(card).findByRole("button", { name: CANCEL_BTN }));
    await flush();
    expect(callsTo(api, CANCEL)).toEqual([{ end_customer_id: "ec_acme", identifiers: ["mp-inject-1"] }]);
    expect(screen.getByText("Cancelled at Stripe")).toBeTruthy();
    expect(screen.getByText(CANCEL_NOTE)).toBeTruthy();
  });

  it("Setup: no card, and no reconcile request, when the flag is off or the tenant is seeded", async () => {
    const api = mockApi(setupRoutes({ [ME]: meWith(false, "self_serve"), [RECONCILE]: { body: { customers: [], note: NOTE } } }));
    renderSetup();
    await screen.findByText(/^Waiting for your first/);
    await flush();
    expect(screen.queryByRole("heading", { name: "Usage reconciliation" })).toBeNull();
    expect(callsTo(api, RECONCILE)).toHaveLength(0);
  });
});

// --- Final fixes: a self-serve token company on Setup ------------------------------------------------------

describe("Setup for a self-serve token company", () => {
  /** `/auth/me` read before the first plan: no unit yet (I1). */
  const ACME_STALE = {
    id: "acme-legal-x7k2", name: "Acme Legal", source: "self_serve" as const, usage_unit: null, unit_label: null,
    per: 1, price_suffix: "/min", singular: "minute", plural: "minutes", stripe_connected: true, stripe_account_id: null,
    features: { cancel_at_source: true, usage_alerts: false, quotes: false },
  };
  const ACME_ME: Me = { email: "owner@acme.example", customer_id: ACME_STALE.id, role: "finance_admin", tenant: ACME_STALE };
  const GROWTH_NET30: Plan = {
    plan_key: "growth", name: "Growth", version: 1, platform_fee_cents: 0,
    collection: { method: "send_invoice", days_until_due: 30 },
    stripe: { product_id: "prod_g", platform_price_id: null, metered_price_id: "price_g_usage" },
    tiers: [{ up_to: null, unit_amount_micros: 2_000 }],
  };
  const STARTER_CARD: Plan = { ...GROWTH_NET30, plan_key: "starter", name: "Starter", collection: { method: "charge_automatically", days_until_due: null } };
  const tokenPlans = (plans: Plan[]): PlanList => ({ unit: "tokens", unit_label: null, per: 1000, price_suffix: "/1K tokens", plans });
  const acmeRoutes = (plans = tokenPlans([GROWTH_NET30]), extra: Record<string, Route> = {}) =>
    setupRoutes({
      [ME]: { body: ACME_ME },
      [PLANS]: { body: plans },
      "GET /api/v1/usage/reconcile": { body: { customers: [], note: "" } },
      ...extra,
    });

  it("I1: reads the unit from /plans when /auth/me predates the first plan: tokens in snippets, reconcile and policy", async () => {
    mockApi(acmeRoutes());
    renderSetup();

    expect(await screen.findByText(/\$0\.002\/1K tokens/)).toBeTruthy();
    fireEvent.click(await screen.findByRole("tab", { name: "Python" }));
    const code = screen.getByRole("tabpanel").textContent ?? "";
    expect(code).toContain('"quantity": 40000,  # tokens');
    expect(code).not.toContain("# seconds");
    // S-12 in Setup too: Growth's $0.002/1K tokens prices the snippet's costs.
    expect(code).toContain('"costs": {"llm": "0.0476", "embedding": "0.0084"}');
    expect(document.body.textContent).toContain("quantity is in tokens");

    const recon = (await screen.findByRole("heading", { name: "Usage reconciliation" })).closest("section") as HTMLElement;
    expect(recon.textContent).toContain("usage ledger, in tokens");
    expect(recon.textContent).not.toContain("minutes");
    expect(screen.getByText("floor 25% · notice 14 days · default cost $0.060/1K tokens · min history 500 tokens")).toBeTruthy();
  });

  it("I2 + wording: says usage events, customers, First usage received and the usage ledger", async () => {
    let mode: SetupStatus["mode"] = "shadow";
    const status = () =>
      setupStatus({ mode, time_to_first_call_seconds: 372 }, { first_call: { ok: true, detail: "First call received 12s ago" } });
    const api = mockApi(
      acmeRoutes(undefined, {
        [STATUS]: () => ({ body: status() }),
        [MODE]: (body) => {
          mode = (body as { mode: SetupStatus["mode"] }).mode;
          return { body: { mode } };
        },
        [SYNC_STRIPE]: { body: { imported: 2 } },
      }),
    );
    renderSetup();

    expect(await screen.findByText("First usage received 12s ago")).toBeTruthy();
    expect(screen.queryByText(/First call/)).toBeNull();
    expect(screen.getByText("Time to first usage: 6 min")).toBeTruthy();
    expect(screen.getByText("Connect Stripe, send usage events, then choose how strict MarginPulse should be.")).toBeTruthy();
    expect(screen.getByText("Links subscriptions already on these plans in Stripe to customers here.")).toBeTruthy();

    const enforce = screen.getByRole("radio", { name: /Enforce: block & hold/ });
    await waitFor(() => expect(enforce.getAttribute("aria-disabled")).toBeNull());
    fireEvent.click(enforce);
    await waitFor(() => expect(callsTo(api, MODE)).toEqual([{ mode: "enforce" }]));
    expect(
      await screen.findByText("Enforce: discounts below the floor need an override, and invoices that don't match the usage ledger are held."),
    ).toBeTruthy();
    const toasts = document.querySelector(".toasts") as HTMLElement;
    await waitFor(() => expect(toasts.textContent).toContain("invoices that don't match the usage ledger are held."));

    fireEvent.click(screen.getByRole("button", { name: "Import existing subscriptions" }));
    await waitFor(() => expect(toasts.textContent).toContain("2 subscriptions linked to customers."));
    expect(document.body.textContent).not.toContain("call ledger");
    expect(document.body.textContent).not.toContain("contact center");
  });

  it("waiting for the first usage event says so, not first call", async () => {
    mockApi(acmeRoutes());
    renderSetup();
    expect(await screen.findByText("Waiting for your first usage event…")).toBeTruthy();
    expect(screen.queryByText("Waiting for your first call…")).toBeNull();
  });

  it("item 9: New customer sends the first card plan's key, with self-serve placeholders", async () => {
    const url = "https://checkout.stripe.com/c/pay/cs_test_acme";
    const api = mockApi(acmeRoutes(tokenPlans([GROWTH_NET30, STARTER_CARD]), { [CHECKOUT]: { body: { url } } }));
    renderSetup();

    const name = await screen.findByLabelText("Customer name");
    expect(name.getAttribute("placeholder")).toBe("Contoso Law");
    expect(screen.getByLabelText("Your reference").getAttribute("placeholder")).toBe("contoso");
    expect(document.body.textContent).not.toContain("contact center");
    fireEvent.change(name, { target: { value: "Contoso Law" } });
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "us" } });
    fireEvent.change(screen.getByLabelText("Your reference"), { target: { value: "contoso" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Checkout link" }));
    await waitFor(() =>
      expect(callsTo(api, CHECKOUT)).toEqual([{ name: "Contoso Law", country: "US", external_ref: "contoso", plan_key: "starter" }]),
    );
  });

  it("item 9: with only invoice plans, New customer points to onboarding's Add customer instead of Checkout", async () => {
    mockApi(acmeRoutes());
    renderSetup();

    const card = (await screen.findByRole("heading", { name: "New customer" })).closest("section") as HTMLElement;
    await waitFor(() => expect(within(card).getByText(/Growth bills by invoice/)).toBeTruthy());
    expect(within(card).queryByRole("button", { name: "Create Checkout link" })).toBeNull();
    expect(within(card).getByRole("link", { name: /Add a customer/ }).getAttribute("href")).toBe("/dashboard/onboarding");
  });
});
