import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard/plans",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
}));

import PlansPage from "../page";
import { ToastProvider } from "../../../../components/Toast";
import type { Me, Plan, PlanList, StripeConnection, TenantSummary } from "../../../../lib/types";

// --- API stub keyed by "METHOD /path" ---------------------------------------------------------------------

type Reply = { status?: number; body: unknown };
type Route = Reply | ((body: unknown) => Reply);

const ME = "GET /api/v1/auth/me";
const PLANS = "GET /api/v1/plans";
const CREATE = "POST /api/v1/plans";
const UPDATE = "PUT /api/v1/plans/growth";
const CONNECTION = "GET /api/v1/stripe/connection";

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
  stripe_connected: true,
  stripe_account_id: "acct_1Acme",
  features: FEATURES,
};
const ACME_TOKENS: TenantSummary = {
  ...ACME,
  usage_unit: "tokens",
  per: 1000,
  price_suffix: "/1K tokens",
  singular: "token",
  plural: "tokens",
};
const AURVA: TenantSummary = {
  id: "aurva",
  name: "Aurva",
  source: "seeded",
  usage_unit: "minutes",
  unit_label: null,
  per: 1,
  price_suffix: "/min",
  singular: "minute",
  plural: "minutes",
  stripe_connected: false,
  stripe_account_id: null,
  features: FEATURES,
};

const owner = (tenant: TenantSummary): Me => ({ email: "owner@acme.example", customer_id: tenant.id, role: "finance_admin", tenant });
const dealDesk = (tenant: TenantSummary): Me => ({ email: "sales@acme.example", customer_id: tenant.id, role: "deal_desk", tenant });

const CONNECTED: StripeConnection = {
  connected: true,
  account_id: "acct_1Acme",
  account_name: "Acme Legal",
  connected_at: "2026-12-11T10:00:00Z",
};
const NOT_CONNECTED: StripeConnection = { connected: false, account_id: null, account_name: null, connected_at: null };

const GROWTH: Plan = {
  plan_key: "growth",
  name: "Growth",
  version: 2,
  platform_fee_cents: 50_000,
  tiers: [
    { up_to: 1_000_000, unit_amount_micros: 2_000 },
    { up_to: null, unit_amount_micros: 1_500 },
  ],
  collection: { method: "send_invoice", days_until_due: 30 },
  stripe: { product_id: "prod_1Growth", platform_price_id: "price_1Fee", metered_price_id: "price_1Usage" },
};

const tokenList = (plans: Plan[]): PlanList => ({ unit: "tokens", unit_label: null, per: 1000, price_suffix: "/1K tokens", plans });
const EMPTY: PlanList = { unit: "minutes", unit_label: null, per: 1, price_suffix: "/min", plans: [] };

/** Aurva's Standard tiers as `GET /plans` sends them: micros, plus the legacy whole-cent field the dashboard no longer reads. */
const AURVA_WIRE_TIERS = [
  { up_to: 10_000, unit_amount_micros: 120_000, unit_amount_cents: 12 },
  { up_to: 50_000, unit_amount_micros: 100_000, unit_amount_cents: 10 },
  { up_to: null, unit_amount_micros: 90_000, unit_amount_cents: 9 },
];
const AURVA_PLANS: PlanList = {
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
      tiers: AURVA_WIRE_TIERS,
      collection: { method: "charge_automatically", days_until_due: null },
      stripe: { product_id: "prod_Std", platform_price_id: "price_StdFee", metered_price_id: "price_StdUsage" },
    },
  ],
};

function renderPlans() {
  return render(
    <ToastProvider>
      <PlansPage />
    </ToastProvider>,
  );
}

async function openDrawer(name: RegExp | string) {
  fireEvent.click(await screen.findByRole("button", { name }));
  return screen.findByRole("dialog");
}

const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const toastText = () => document.querySelector(".toasts")?.textContent ?? "";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// --- S-Plans ----------------------------------------------------------------------------------------------

describe("Plans", () => {
  it("new plan: pick tokens, price 0.002 → live example, and Create plan POSTs the plan body", async () => {
    const created = { ...GROWTH, version: 1, platform_fee_cents: 0, tiers: [{ up_to: null, unit_amount_micros: 2_000 }] };
    let list = EMPTY;
    const api = mockApi({
      [ME]: { body: owner(ACME) },
      [PLANS]: () => ({ body: list }),
      [CONNECTION]: { body: CONNECTED },
      [CREATE]: () => {
        list = tokenList([created]);
        return { status: 201, body: created };
      },
    });
    renderPlans();

    expect(await screen.findByRole("heading", { level: 1, name: "Plans" })).toBeTruthy();
    expect(await screen.findByText("No plans yet")).toBeTruthy();
    const dialog = await openDrawer("New plan");
    expect(within(dialog).getByRole("heading", { name: "New plan" })).toBeTruthy();

    type(within(dialog).getByLabelText("Plan name"), "Growth");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Tokens" }));
    type(within(dialog).getByLabelText("Price per 1K tokens"), "0.002");
    expect(within(dialog).getByText("40,000 tokens → $0.08")).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: "Create plan" }));
    await flush();

    expect(callsTo(api, CREATE)).toEqual([
      {
        name: "Growth",
        unit: "tokens",
        tiers: [{ up_to_display: null, unit_amount_micros: 2000 }],
        collection: { method: "charge_automatically", days_until_due: null },
        platform_fee_cents: 0,
      },
    ]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toastText()).toContain("Plan created");
    expect(await screen.findByText("every token @ $0.002/1K tokens")).toBeTruthy();
    // The unit is chosen now: a second plan reuses it, so the picker is gone.
    const second = await openDrawer("New plan");
    expect(within(second).queryByRole("radiogroup", { name: "Unit" })).toBeNull();
    expect(within(second).getByText(/Priced in tokens/)).toBeTruthy();
  });

  it("cost-weighted: the checkbox reveals a target margin and the body carries it", async () => {
    const created = { ...GROWTH, version: 1, platform_fee_cents: 0, tiers: [{ up_to: null, unit_amount_micros: 2_000 }] };
    const api = mockApi({
      [ME]: { body: owner(ACME) },
      [PLANS]: { body: EMPTY },
      [CONNECTION]: { body: CONNECTED },
      [CREATE]: { status: 201, body: created },
    });
    renderPlans();
    const dialog = await openDrawer("New plan");
    type(within(dialog).getByLabelText("Plan name"), "Growth");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Tokens" }));
    type(within(dialog).getByLabelText("Price per 1K tokens"), "0.002");
    fireEvent.click(within(dialog).getByLabelText("Weight usage by cost"));
    type(within(dialog).getByLabelText("Target gross margin (%)"), "70");
    fireEvent.click(within(dialog).getByRole("button", { name: "Create plan" }));
    await flush();
    expect(callsTo(api, CREATE)[0]).toMatchObject({ billing_basis: "cost_weighted", target_margin_pct: 70 });
  });

  it("checks the form before sending anything: name, unit, every tier price", async () => {
    const api = mockApi({ [ME]: { body: owner(ACME) }, [PLANS]: { body: EMPTY }, [CONNECTION]: { body: CONNECTED } });
    renderPlans();
    const dialog = await openDrawer("New plan");

    expect(within(dialog).getByText("Choose a unit to set tier prices.")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Create plan" }));
    await flush();
    expect(within(dialog).getByText("Enter a name for the plan.")).toBeTruthy();
    expect(within(dialog).getByText("Choose a unit for your first plan.")).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("radio", { name: "Custom" }));
    type(within(dialog).getByLabelText("Unit name"), "Page!");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Send an invoice (net 30)" }));
    type(within(dialog).getByLabelText("Platform fee per month"), "49.999");
    fireEvent.click(within(dialog).getByRole("button", { name: "Add tier" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Create plan" }));
    await flush();
    expect(within(dialog).getByText("Use lowercase letters and spaces, e.g. page.")).toBeTruthy();
    expect(within(dialog).getByText("Enter the fee in dollars and cents, e.g. 500 or 49.99.")).toBeTruthy();
    expect(within(dialog).getByText("Enter where this tier ends.")).toBeTruthy();
    expect(within(dialog).getAllByText("Enter a price.")).toHaveLength(2);
    expect(callsTo(api, CREATE)).toEqual([]);

    type(within(dialog).getByLabelText("Plan name"), "Docs");
    type(within(dialog).getByLabelText("Unit name"), "page");
    type(within(dialog).getByLabelText("Platform fee per month"), "49.99");
    const upTo = within(dialog).getAllByLabelText("Up to");
    const prices = within(dialog).getAllByLabelText("Price per page");
    type(upTo[0], "1,000");
    type(prices[0], "0.05");
    type(prices[1], "0.04");
    expect(within(dialog).getByText("100 pages → $5.00")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Create plan" }));
    await flush();
    expect(callsTo(api, CREATE)).toEqual([
      {
        name: "Docs",
        unit: "custom",
        unit_label: "page",
        tiers: [
          { up_to_display: 1000, unit_amount_micros: 50_000 },
          { up_to_display: null, unit_amount_micros: 40_000 },
        ],
        collection: { method: "send_invoice", days_until_due: 30 },
        platform_fee_cents: 4999,
      },
    ]);
  });

  it("removing a tier keeps focus inside the editor, even at the five-tier cap", async () => {
    mockApi({ [ME]: { body: owner(ACME) }, [PLANS]: { body: EMPTY }, [CONNECTION]: { body: CONNECTED } });
    renderPlans();
    const dialog = await openDrawer("New plan");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Tokens" }));
    for (let i = 0; i < 4; i++) fireEvent.click(within(dialog).getByRole("button", { name: "Add tier" }));
    expect((within(dialog).getByRole("button", { name: "Add tier" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove tier 3" }));
    await flush();
    const active = document.activeElement as HTMLElement;
    expect(active).not.toBe(document.body);
    expect(within(dialog).getByRole("group", { name: "Usage tiers" }).contains(active)).toBe(true);
    // Below the cap "Add tier" is enabled again and takes the focus.
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove tier 2" }));
    await flush();
    expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Add tier" }));
  });

  it("marks the unit picker invalid and focuses it when it is the only problem", async () => {
    mockApi({ [ME]: { body: owner(ACME) }, [PLANS]: { body: EMPTY }, [CONNECTION]: { body: CONNECTED } });
    renderPlans();
    const dialog = await openDrawer("New plan");
    type(within(dialog).getByLabelText("Plan name"), "Docs");
    fireEvent.click(within(dialog).getByRole("button", { name: "Create plan" }));
    await flush();
    const group = within(dialog).getByRole("radiogroup", { name: "Unit" });
    expect(group.getAttribute("aria-invalid")).toBe("true");
    const err = within(dialog).getByText("Choose a unit for your first plan.");
    expect(group.getAttribute("aria-describedby")).toContain(err.id);
    expect(group.contains(document.activeElement)).toBe(true);
  });

  it("edit: shows the archive notice, keeps the unit and PUTs the new prices to the plan key", async () => {
    const api = mockApi({
      [ME]: { body: owner(ACME_TOKENS) },
      [PLANS]: { body: tokenList([GROWTH]) },
      [CONNECTION]: { body: CONNECTED },
      [UPDATE]: { body: { ...GROWTH, version: 3 } },
    });
    renderPlans();

    const dialog = await openDrawer("Edit Growth");
    expect(
      within(dialog).getByText(
        "Saving creates new Stripe prices. Existing customers keep their current prices until you move them with a plan change in Deal Desk.",
      ),
    ).toBeTruthy();
    expect(within(dialog).queryByRole("radiogroup", { name: "Unit" })).toBeNull();
    expect((within(dialog).getByLabelText("Plan name") as HTMLInputElement).value).toBe("Growth");
    expect((within(dialog).getByLabelText("Platform fee per month") as HTMLInputElement).value).toBe("500");
    expect(within(dialog).getByRole("radio", { name: "Send an invoice (net 30)" }).getAttribute("aria-checked")).toBe("true");
    const prices = within(dialog).getAllByLabelText("Price per 1K tokens") as HTMLInputElement[];
    expect(prices.map((p) => p.value)).toEqual(["0.002", "0.0015"]);
    expect((within(dialog).getAllByLabelText("Up to")[0] as HTMLInputElement).value).toBe("1,000,000");

    type(prices[1], "0.001");
    fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await flush();

    expect(callsTo(api, UPDATE)).toEqual([
      {
        name: "Growth",
        tiers: [
          { up_to_display: 1_000_000, unit_amount_micros: 2_000 },
          { up_to_display: null, unit_amount_micros: 1_000 },
        ],
        collection: { method: "send_invoice", days_until_due: 30 },
        platform_fee_cents: 50_000,
      },
    ]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toastText()).toContain("Plan saved");
  });

  it("lists each plan with its tiers, fee, collection and Stripe ids linked to the company's test dashboard", async () => {
    mockApi({ [ME]: { body: owner(ACME_TOKENS) }, [PLANS]: { body: tokenList([GROWTH]) }, [CONNECTION]: { body: CONNECTED } });
    renderPlans();

    const card = (await screen.findByRole("heading", { level: 2, name: "Growth" })).closest("li") as HTMLElement;
    expect(card.textContent).toContain("first 1,000,000 tokens @ $0.002/1K tokens · after that @ $0.0015/1K tokens");
    expect(card.textContent).toContain("+ $500/month platform fee");
    expect(card.textContent).toContain("Invoice, net 30");
    expect(card.textContent).toContain("Version 2");
    const usage = within(card).getByRole("link", { name: /price_1Usage/ });
    expect(usage.getAttribute("href")).toContain("/test/prices/price_");
    expect(usage.getAttribute("href")).toBe("https://dashboard.stripe.com/acct_1Acme/test/prices/price_1Usage");
    expect(usage.getAttribute("target")).toBe("_blank");
    expect(within(card).getByRole("link", { name: /price_1Fee/ }).getAttribute("href")).toBe(
      "https://dashboard.stripe.com/acct_1Acme/test/prices/price_1Fee",
    );
    expect(within(card).getByRole("link", { name: /prod_1Growth/ }).getAttribute("href")).toBe(
      "https://dashboard.stripe.com/acct_1Acme/test/products/prod_1Growth",
    );
  });

  it("seeded workspace (Aurva): the list only — no New plan or Edit — with tier lines exactly as today", async () => {
    const api = mockApi({ [ME]: { body: owner(AURVA) }, [PLANS]: { body: AURVA_PLANS } });
    renderPlans();

    const card = (await screen.findByRole("heading", { level: 2, name: "Standard" })).closest("li") as HTMLElement;
    expect(card.textContent).toContain("first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090");
    expect(card.textContent).toContain("Card");
    expect(within(card).getByRole("link", { name: /price_StdUsage/ }).getAttribute("href")).toBe(
      "https://dashboard.stripe.com/test/prices/price_StdUsage",
    );
    expect(screen.queryByRole("button", { name: "New plan" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Edit/ })).toBeNull();
    expect(callsTo(api, CONNECTION)).toEqual([]);
  });

  it("deal desk on a self-serve workspace sees the plans but can't create or edit them", async () => {
    mockApi({ [ME]: { body: dealDesk(ACME_TOKENS) }, [PLANS]: { body: tokenList([GROWTH]) }, [CONNECTION]: { body: CONNECTED } });
    renderPlans();

    const button = await screen.findByRole("button", { name: "New plan" });
    await flush();
    expect(button.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Only finance admins can create or edit plans.")).toBeTruthy();
    fireEvent.click(button);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Edit Growth" }).getAttribute("aria-disabled")).toBe("true");
  });

  it("asks for Stripe first when the company hasn't connected a key", async () => {
    mockApi({ [ME]: { body: owner({ ...ACME, stripe_connected: false }) }, [PLANS]: { body: EMPTY }, [CONNECTION]: { body: NOT_CONNECTED } });
    renderPlans();

    expect(await screen.findByText(/Connect Stripe first/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "New plan" }).getAttribute("aria-disabled")).toBe("true");
    // Stripe is connected in onboarding step 1, not on Setup.
    expect(screen.getByRole("link", { name: "Open onboarding" }).getAttribute("href")).toBe("/dashboard/onboarding");
    expect(screen.queryByRole("link", { name: "Open Setup" })).toBeNull();
  });

  it("stops at three plans", async () => {
    const plans = ["growth", "scale", "pro"].map((key) => ({ ...GROWTH, plan_key: key, name: key[0].toUpperCase() + key.slice(1) }));
    mockApi({ [ME]: { body: owner(ACME_TOKENS) }, [PLANS]: { body: tokenList(plans) }, [CONNECTION]: { body: CONNECTED } });
    renderPlans();

    expect(await screen.findByText("A company can have at most 3 plans.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "New plan" }).getAttribute("aria-disabled")).toBe("true");
  });

  it("shows Stripe's refusal inside the form and keeps what was typed", async () => {
    mockApi({
      [ME]: { body: owner(ACME_TOKENS) },
      [PLANS]: { body: tokenList([GROWTH]) },
      [CONNECTION]: { body: CONNECTED },
      [CREATE]: { status: 502, body: { error: { code: "request_error", message: "Stripe could not save this plan." } } },
    });
    renderPlans();

    const dialog = await openDrawer("New plan");
    type(within(dialog).getByLabelText("Plan name"), "Scale");
    type(within(dialog).getByLabelText("Price per 1K tokens"), "0.001");
    fireEvent.click(within(dialog).getByRole("button", { name: "Create plan" }));
    await flush();

    expect(within(dialog).getByRole("alert").textContent).toContain("Stripe could not save this plan.");
    expect((within(dialog).getByLabelText("Plan name") as HTMLInputElement).value).toBe("Scale");
  });
});
