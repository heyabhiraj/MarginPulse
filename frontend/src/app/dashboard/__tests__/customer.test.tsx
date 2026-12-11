import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

const params = { id: "ec_bluefin" };
vi.mock("next/navigation", () => ({
  usePathname: () => `/dashboard/customers/${params.id}`,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
  useParams: () => params,
}));

import CustomerPage from "../customers/[id]/page";
import { ToastProvider } from "../../../components/Toast";
import { PortalButton } from "../_pulse/PortalButton";
import { alertsEnabled } from "../_pulse/alerts";
import { clock, day } from "../../../lib/format";
import { blockedDeal, bluefin, harbor, lantern, marginDetail, marginList, mockApi, northwind, scheduledDeal } from "./fixtures";

const LIST = "/api/v1/margin/customers";

function renderPage() {
  return render(
    <ToastProvider>
      <CustomerPage />
    </ToastProvider>,
  );
}

/** `Lowest price` → `$0.167/min` from the MathCard definition list. */
function mathValue(label: string): string {
  const term = screen.getAllByText(label, { selector: "dl.math dt" })[0];
  return term.nextElementSibling?.textContent ?? "";
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  params.id = "ec_bluefin";
});

describe("Customer detail (S2)", () => {
  it("shows the math from the API: cost basis, floor, lowest price, price and margin", async () => {
    mockApi({
      [LIST]: { body: marginList([bluefin, lantern, northwind]) },
      [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin) },
    });
    renderPage();

    expect(await screen.findByRole("heading", { level: 1, name: "Bluefin Health" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Why this customer is below floor" })).toBeTruthy();
    expect(mathValue("Cost basis")).toBe("$0.125/min");
    expect(mathValue("Floor")).toBe("25%");
    expect(mathValue("Lowest price")).toBe("$0.167/min");
    expect(mathValue("You charge")).toBe("$0.117/min");
    expect(mathValue("Margin")).toContain("−6.4%");
    expect(mathValue("Margin")).toContain("Below floor");
    expect(screen.getByText("trailing 30 days · 40,120 billable min")).toBeTruthy();
  });

  it("R-44: reads the floor from the detail payload and never fetches the customer list", async () => {
    const api = mockApi({
      [`${LIST}/ec_bluefin`]: {
        body: marginDetail(bluefin, { policy: { floor_bps: 3000, at_risk_band_bps: 500, enforcement_mode: "shadow" } }),
      },
    });
    renderPage();

    expect(await screen.findByRole("heading", { level: 1, name: "Bluefin Health" })).toBeTruthy();
    expect(mathValue("Floor")).toBe("30%");
    expect(screen.getByRole("img", { name: /floor 30%/ })).toBeTruthy();
    expect(api.mock.calls.map(([input]) => String(input))).not.toContain(LIST);
    // The identity lookup (role gates) is the only other request.
    expect(api.mock.calls.every(([input]) => String(input).startsWith(`${LIST}/`) || String(input) === "/api/v1/auth/me")).toBe(true);
  });

  it("R-44: links the Stripe customer to the Stripe dashboard in a new tab", async () => {
    mockApi({ [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin, { stripe_customer_id: "cus_QbAur7Bluefin01" }) } });
    renderPage();

    const link = await screen.findByRole("link", { name: /cus_QbAu.*opens Stripe/ });
    expect(link.getAttribute("href")).toBe("https://dashboard.stripe.com/test/customers/cus_QbAur7Bluefin01");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(link.textContent).toContain("cus_");
    expect(link.getAttribute("title")).toBe("cus_QbAur7Bluefin01");
  });

  it("shows the cost table as the text equivalent of the cost-mix chart", async () => {
    mockApi({
      [LIST]: { body: marginList([bluefin]) },
      [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin) },
    });
    renderPage();

    const table = await screen.findByRole("table", { name: "Cost per minute by component for Bluefin Health" });
    const cells = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => Array.from(row.querySelectorAll("th,td")).map((c) => c.textContent?.trim()));
    expect(cells).toEqual([
      ["STT", "$0.010", "8%"],
      ["LLM", "$0.055", "44%"],
      ["TTS", "$0.045", "36%"],
      ["Telephony", "$0.015", "12%"],
      ["Total", "$0.125", "100%"],
    ]);
  });

  it("takes the cost table total from the API and keeps the shares summing to 100%", async () => {
    // 12.5 / 12.5 / 37.5 / 37.5 → plain rounding shows 13 + 13 + 38 + 38 = 102%.
    const evenMix = {
      ...bluefin,
      cost_micros_per_min: 121_000, // the API's per-minute total (its own rounding), not the UI's sum of parts
      cost_mix_micros_per_min: { stt: 15_000, llm: 15_000, tts: 45_000, telephony: 45_000 },
    };
    mockApi({
      [LIST]: { body: marginList([evenMix]) },
      [`${LIST}/ec_bluefin`]: { body: marginDetail(evenMix) },
    });
    renderPage();

    const table = await screen.findByRole("table", { name: "Cost per minute by component for Bluefin Health" });
    const rows = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => Array.from(row.querySelectorAll("th,td")).map((c) => c.textContent?.trim() ?? ""));
    const parts = rows.slice(0, -1);
    expect(parts.reduce((sum, r) => sum + Number.parseInt(r[2], 10), 0)).toBe(100);
    expect(rows.at(-1)).toEqual(["Total", "$0.121", "100%"]);
  });

  it("links Request discount and Change plan to the Deal Desk for this customer", async () => {
    mockApi({
      [LIST]: { body: marginList([bluefin]) },
      [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin) },
    });
    renderPage();

    const discount = await screen.findByRole("link", { name: "Request discount" });
    expect(discount.getAttribute("href")).toBe("/dashboard/deals?customer=ec_bluefin&kind=discount");
    expect(screen.getByRole("link", { name: "Change plan" }).getAttribute("href")).toBe(
      "/dashboard/deals?customer=ec_bluefin&kind=reprice",
    );
  });

  it("lists recent calls and the deal history", async () => {
    mockApi({
      [LIST]: { body: marginList([bluefin]) },
      [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin) },
    });
    renderPage();

    const calls = await screen.findByRole("table", { name: "Recent calls for Bluefin Health" });
    const first = within(calls).getAllByRole("row")[1];
    expect(first.textContent).toContain("call_00412");
    // The fixture's offset-less SQLite time is UTC, not the viewer's local time.
    const utc = "2026-12-10T14:02:00Z";
    expect(first.querySelector("time")?.textContent).toBe(`${day(utc)} · ${clock(utc)}`);
    expect(first.textContent).toContain("10m 52s");
    expect(first.textContent).toContain("$1.38");
    expect(screen.getByRole("heading", { name: "Recent calls (2)" })).toBeTruthy();

    const history = screen.getByRole("list", { name: "Deal history" });
    const items = within(history).getAllByRole("listitem");
    expect(items[0].textContent).toContain("10% discount · next invoice");
    expect(items[0].textContent).toContain("Blocked");
    expect(items[1].textContent).toContain("Change plan → Premium");
    expect(items[1].textContent).toContain("Scheduled");
    expect(items[1].textContent).toContain("AI agent");
  });

  it("M2: shows who asked the way Deal Desk does — API key without its prefix, the MCP agent as the AI agent", async () => {
    const apiDeal = { ...blockedDeal, id: "deal_3", requester_kind: "api" as const, requested_by: "api:ops" };
    mockApi({
      [LIST]: { body: marginList([bluefin]) },
      [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin, { deals: [apiDeal, scheduledDeal] }) },
    });
    renderPage();

    const history = await screen.findByRole("list", { name: "Deal history" });
    const [api, agent] = within(history).getAllByRole("listitem").map((li) => li.querySelector(".actor")!);
    expect(api.textContent).toBe("API · ops");
    expect(agent.textContent).toBe("AI agent");
    expect(agent.classList.contains("agent")).toBe(true);
    expect(agent.getAttribute("title")).toBe("agent:mcp");
  });

  it("explains a default cost basis with the exact copy", async () => {
    mockApi({
      [LIST]: { body: marginList([bluefin]) },
      [`${LIST}/ec_bluefin`]: {
        body: marginDetail(bluefin, { basis: { micros_per_min: 60_000, minutes: 120, source: "default" }, min_price_micros_per_min: 80_000 }),
      },
    });
    renderPage();

    expect(
      await screen.findByText("Not enough call history for Bluefin Health (120 min). Using your default cost of $0.060/min."),
    ).toBeTruthy();
    expect(screen.getByText("default cost (not enough call history)")).toBeTruthy();
    expect(mathValue("Lowest price")).toBe("$0.080/min");
  });

  it("R-13: a customer with no usage shows No usage yet and dashes", async () => {
    params.id = "ec_harbor";
    mockApi({
      [LIST]: { body: marginList([bluefin, harbor]) },
      [`${LIST}/ec_harbor`]: {
        body: marginDetail(harbor, {
          basis: { micros_per_min: 60_000, minutes: 0, source: "default" },
          min_price_micros_per_min: 80_000,
          recent_calls: [],
          deals: [],
        }),
      },
    });
    renderPage();

    expect(await screen.findByRole("heading", { level: 1, name: "Harbor Telecare" })).toBeTruthy();
    expect(mathValue("You charge")).toBe("—");
    expect(mathValue("Margin")).toContain("—");
    expect(mathValue("Margin")).toContain("No usage yet");
    expect(screen.getByText("No calls yet for this customer.")).toBeTruthy();
    expect(screen.getByText("No discount or plan requests yet.")).toBeTruthy();
  });

  it("says when the customer does not exist", async () => {
    params.id = "ec_missing";
    mockApi({ [LIST]: { body: marginList([bluefin]) } });
    renderPage();

    expect(await screen.findByRole("heading", { name: "Customer not found" })).toBeTruthy();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("link", { name: "Back to Margin Pulse" }).getAttribute("href")).toBe("/dashboard");
  });
});

describe("Customer detail: Portal link (Task 18)", () => {
  const PORTAL = "https://billing.stripe.com/p/session/test_abc";

  function portalFetch(reply: { status?: number; body: unknown }) {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).replace(/\?.*$/, "");
      const method = (init?.method ?? "GET").toUpperCase();
      const r =
        method === "POST" && path === "/api/v1/customers/ec_bluefin/portal"
          ? reply
          : path === `${LIST}/ec_bluefin`
            ? { body: marginDetail(bluefin) }
            : { status: 404, body: { detail: "Not Found" } };
      const status = r.status ?? 200;
      return { ok: status < 400, status, headers: new Headers(), json: async () => r.body };
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("requests a portal session on click (not on render), then offers an Open portal link; never window.open", async () => {
    const api = portalFetch({ body: { url: PORTAL } });
    const open = vi.fn();
    vi.stubGlobal("open", open);
    renderPage();
    const btn = await screen.findByRole("button", { name: "Portal link ↗" });
    expect(api.mock.calls.some(([u, i]) => String(u).includes("/portal") && (i as RequestInit | undefined)?.method === "POST")).toBe(false);
    fireEvent.click(btn);
    const link = await screen.findByRole("link", { name: "Open portal ↗" });
    expect(link.getAttribute("href")).toBe(PORTAL);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(open).not.toHaveBeenCalled();
    expect(api.mock.calls.filter(([u]) => String(u) === "/api/v1/customers/ec_bluefin/portal")).toHaveLength(1);
  });

  it("shows a loading state while the portal URL is requested", async () => {
    let release: (v: unknown) => void = () => {};
    const gate = new Promise((r) => (release = r));
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).replace(/\?.*$/, "");
      if (init?.method === "POST") {
        await gate;
        return { ok: true, status: 200, headers: new Headers(), json: async () => ({ url: PORTAL }) };
      }
      const body = path === `${LIST}/ec_bluefin` ? marginDetail(bluefin) : { detail: "Not Found" };
      return { ok: path === `${LIST}/ec_bluefin`, status: path === `${LIST}/ec_bluefin` ? 200 : 404, headers: new Headers(), json: async () => body };
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Portal link ↗" }));
    const busy = await screen.findByRole("button", { name: /Opening/ });
    expect(busy.getAttribute("aria-busy")).toBe("true");
    expect(busy.getAttribute("aria-disabled")).toBe("true");
    release(null);
    expect(await screen.findByRole("link", { name: "Open portal ↗" })).toBeTruthy();
  });

  it("keeps the visible text at the start of the accessible name in both states (WCAG 2.5.3)", async () => {
    let release: (v: unknown) => void = () => {};
    const gate = new Promise((r) => (release = r));
    vi.stubGlobal("fetch", vi.fn(async () => {
      await gate;
      return { ok: true, status: 200, headers: new Headers(), json: async () => ({ url: PORTAL }) };
    }));
    render(
      <ToastProvider>
        <PortalButton endCustomerId="ec_bluefin" forName="Bluefin Health" />
      </ToastProvider>,
    );
    const idle = screen.getByRole("button", { name: "Portal link ↗ for Bluefin Health" });
    expect(idle.textContent).toBe("Portal link ↗");
    fireEvent.click(idle);
    const busy = await screen.findByRole("button", { name: /^Opening…/ });
    expect(busy.textContent?.trim()).toBe("Opening…");
    expect(busy.getAttribute("aria-label")).toBe("Opening… for Bluefin Health");
    release(null);
    expect(await screen.findByRole("link", { name: "Open portal ↗ for Bluefin Health" })).toBeTruthy();
  });

  it("says so when the portal can't be opened", async () => {
    portalFetch({ status: 409, body: { detail: "Connect Stripe first" } });
    const open = vi.fn();
    vi.stubGlobal("open", open);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Portal link ↗" }));
    expect(await screen.findByText("Couldn't open the portal")).toBeTruthy();
    expect(screen.getByText("Connect Stripe first")).toBeTruthy();
    expect(open).not.toHaveBeenCalled();
  });

  it("explains a 404 and a 502 in plain words", async () => {
    portalFetch({ status: 404, body: { detail: "Not Found" } });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Portal link ↗" }));
    expect(await screen.findByText("This customer isn't linked to Stripe yet.")).toBeTruthy();
    cleanup();
    portalFetch({ status: 502, body: { detail: "boom" } });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Portal link ↗" }));
    expect(await screen.findByText("Stripe couldn't open the portal. Try again.")).toBeTruthy();
  });
});

describe("Customer detail (batch 2): non-minute usage wording and plan link", () => {
  const TOKENS = { unit: "tokens" as const, per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" };
  const plan = (key: string) => ({ plan_key: key, name: key, tiers: [], platform_fee_cents: 0 });

  it("tokens: Recent usage without a Duration column, quantity in tokens", async () => {
    mockApi({
      [`${LIST}/ec_bluefin`]: {
        body: marginDetail(bluefin, {
          unit: TOKENS,
          minutes: 1,
          recent_calls: [{ call_id: "u1", started_at: "2026-12-10T14:02:00", duration_seconds: 0, billable_minutes: 1, cost_total_micros: 1000 }],
        }),
      },
    });
    renderPage();
    expect(await screen.findByRole("heading", { name: "Recent usage (1)" })).toBeTruthy();
    expect(screen.queryByRole("columnheader", { name: "Duration" })).toBeNull();
    expect(screen.getByRole("columnheader", { name: "Billable tokens" })).toBeTruthy();
    expect(screen.getByText("1 token", { selector: "td" })).toBeTruthy();
    expect(screen.queryByText(/call_id · started · duration/)).toBeNull();
  });

  it("C1: tokens with only an llm cost show a one-row llm table, no voice components", async () => {
    const llmOnly = { ...bluefin, cost_micros_per_min: 8_000, cost_mix_micros_per_min: { llm: 8_000 } };
    mockApi({ [`${LIST}/ec_bluefin`]: { body: marginDetail(llmOnly, { unit: TOKENS }) } });
    renderPage();
    const table = await screen.findByRole("table", { name: "Cost per 1K tokens by component for Bluefin Health" });
    const cells = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => Array.from(row.querySelectorAll("th,td")).map((c) => c.textContent?.trim()));
    expect(cells).toEqual([
      ["llm", "$0.008", "100%"],
      ["Total", "$0.008", "100%"],
    ]);
  });

  it("item 11: a default cost basis for tokens says usage history, in the note and the math card", async () => {
    mockApi({
      [`${LIST}/ec_bluefin`]: {
        body: marginDetail(bluefin, { unit: TOKENS, basis: { micros_per_min: 60_000, minutes: 120, source: "default" }, min_price_micros_per_min: 80_000 }),
      },
    });
    renderPage();
    expect(
      await screen.findByText("Not enough usage history for Bluefin Health (120 tokens). Using your default cost of $0.060/1K tokens."),
    ).toBeTruthy();
    expect(screen.getByText("default cost (not enough usage history)")).toBeTruthy();
    expect(document.body.textContent).not.toContain("call history");
  });

  it("tokens: empty cost mix says usage event", async () => {
    mockApi({ [`${LIST}/ec_bluefin`]: { body: marginDetail(harbor, { unit: TOKENS, recent_calls: [] }) } });
    renderPage();
    expect(await screen.findByText("Cost mix appears after the first usage event.")).toBeTruthy();
  });

  it("Aurva keeps Recent calls and the Duration column", async () => {
    mockApi({ [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin) } });
    renderPage();
    expect(await screen.findByRole("heading", { name: "Recent calls (2)" })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Duration" })).toBeTruthy();
  });

  it("hides Change plan once a tokens company is known to have fewer than 2 plans; keeps it otherwise", async () => {
    mockApi({
      [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin, { unit: TOKENS }) },
      "/api/v1/plans": { body: { unit: TOKENS, plans: [plan("only")] } },
    });
    renderPage();
    await screen.findByRole("heading", { level: 1, name: "Bluefin Health" });
    await waitFor(() => expect(screen.queryByRole("link", { name: "Change plan" })).toBeNull());
    expect(screen.getByRole("link", { name: "Request discount" })).toBeTruthy();
    cleanup();
    mockApi({
      [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin, { unit: TOKENS }) },
      "/api/v1/plans": { body: { unit: TOKENS, plans: [plan("a"), plan("b")] } },
    });
    renderPage();
    expect(await screen.findByRole("link", { name: "Change plan" })).toBeTruthy();
  });

  it("a non-minute tenant gets no Change plan link while /plans is still loading", async () => {
    let release: (v: unknown) => void = () => {};
    const gate = new Promise((r) => (release = r));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input).replace(/\?.*$/, "");
      if (path === "/api/v1/plans") {
        await gate;
        return { ok: true, status: 200, headers: new Headers(), json: async () => ({ unit: TOKENS, plans: [plan("only")] }) };
      }
      const ok = path === `${LIST}/ec_bluefin`;
      return { ok, status: ok ? 200 : 404, headers: new Headers(), json: async () => (ok ? marginDetail(bluefin, { unit: TOKENS }) : { detail: "Not Found" }) };
    }));
    renderPage();
    await screen.findByRole("heading", { level: 1, name: "Bluefin Health" });
    await screen.findByRole("link", { name: "Request discount" });
    expect(screen.queryByRole("link", { name: "Change plan" })).toBeNull();
    release(null);
    await waitFor(() => expect(screen.queryByRole("link", { name: "Change plan" })).toBeNull());
  });

  it("Aurva with plans unreachable still shows Change plan", async () => {
    mockApi({ [`${LIST}/ec_bluefin`]: { body: marginDetail(bluefin) } });
    renderPage();
    expect(await screen.findByRole("link", { name: "Change plan" })).toBeTruthy();
  });
});

// --- Task 22: usage alerts ----------------------------------------------------------------------------------

const ALERT_ME = (usageAlerts: boolean, role: "finance_admin" | "deal_desk" = "finance_admin") => ({
  email: "owner@acme.example",
  customer_id: "t_acme",
  role,
  tenant: {
    id: "t_acme", name: "Acme Legal", source: "self_serve", usage_unit: "tokens", unit_label: null, per: 1000,
    price_suffix: "/1K tokens", singular: "token", plural: "tokens", stripe_connected: true, stripe_account_id: "acct_1",
    features: { cancel_at_source: true, usage_alerts: usageAlerts, quotes: true },
  },
});

describe("Customer detail (Task 22): Set usage alert", () => {
  function alertFetch(opts: { usageAlerts?: boolean; role?: "finance_admin" | "deal_desk"; put?: { status?: number; body: unknown } } = {}) {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).replace(/\?.*$/, "");
      const method = (init?.method ?? "GET").toUpperCase();
      const r =
        method === "PUT" && path === "/api/v1/customers/ec_bluefin/alert"
          ? (opts.put ?? { body: { end_customer_id: "ec_bluefin", threshold_units: null, stripe_alert_id: null } })
          : path === `${LIST}/ec_bluefin` ? { body: marginDetail(bluefin, { unit: { unit: "tokens", per: 1000, price_suffix: "/1K tokens", singular: "token", plural: "tokens" } }) }
          : path === "/api/v1/auth/me" ? { body: ALERT_ME(opts.usageAlerts ?? true, opts.role) }
          : { status: 404, body: { detail: "Not Found" } };
      const status = r.status ?? 200;
      return { ok: status < 400, status, headers: new Headers(), json: async () => r.body };
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }
  const puts = (m: ReturnType<typeof alertFetch>) =>
    m.mock.calls.filter(([, i]) => (i as RequestInit | undefined)?.method === "PUT");

  it("Save alert PUTs the threshold in the unit's own quantity", async () => {
    const api = alertFetch();
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Set usage alert" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Stripe checks usage about once a minute.")).toBeTruthy();
    await userEvent.type(within(dialog).getByLabelText(/Alert me when Bluefin Health passes/), "5000000");
    expect(within(dialog).getByText("tokens")).toBeTruthy();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save alert" }));
    await waitFor(() => expect(puts(api)).toHaveLength(1));
    const [url, init] = puts(api)[0];
    expect(String(url)).toBe("/api/v1/customers/ec_bluefin/alert");
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ threshold_units: 5000000 });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("Remove alert PUTs null", async () => {
    const api = alertFetch();
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Set usage alert" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Remove alert" }));
    await waitFor(() => expect(puts(api)).toHaveLength(1));
    expect(JSON.parse(String((puts(api)[0][1] as RequestInit).body))).toEqual({ threshold_units: null });
  });

  it("does not save an empty or non-positive threshold", async () => {
    const api = alertFetch();
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Set usage alert" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save alert" }));
    expect(within(dialog).getByRole("alert").textContent).toMatch(/whole number/i);
    expect(puts(api)).toHaveLength(0);
  });

  it("shows the server's message when saving fails and keeps the dialog open", async () => {
    alertFetch({ put: { status: 409, body: { detail: "Create a plan first: alerts need your Stripe meter." } } });
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Set usage alert" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText(/Alert me when/), "10");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save alert" }));
    expect(await within(dialog).findByText(/Create a plan first/)).toBeTruthy();
  });

  it("flag off or deal desk: no Set usage alert action (once /auth/me has resolved)", async () => {
    const meCalls = (m: ReturnType<typeof alertFetch>) => m.mock.calls.filter(([u]) => String(u) === "/api/v1/auth/me").length;
    const settled = async (m: ReturnType<typeof alertFetch>) => {
      await waitFor(() => expect(meCalls(m)).toBeGreaterThan(0));
      await new Promise((r) => setTimeout(r, 20));
    };
    const off = alertFetch({ usageAlerts: false });
    renderPage();
    await screen.findByRole("heading", { level: 1, name: "Bluefin Health" });
    await settled(off);
    expect(screen.queryByRole("button", { name: "Set usage alert" })).toBeNull();
    cleanup();
    const desk = alertFetch({ role: "deal_desk" });
    renderPage();
    await screen.findByRole("heading", { level: 1, name: "Bluefin Health" });
    await settled(desk);
    expect(screen.queryByRole("button", { name: "Set usage alert" })).toBeNull();
  });

  it("the dialog forgets what was typed and any error after Cancel", async () => {
    alertFetch();
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Set usage alert" }));
    let dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText(/Alert me when/), "abc");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save alert" }));
    expect(within(dialog).getByRole("alert").textContent).toMatch(/whole number/i);
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Set usage alert" }));
    dialog = await screen.findByRole("dialog");
    expect((within(dialog).getByLabelText(/Alert me when/) as HTMLInputElement).value).toBe("");
    expect(within(dialog).getByRole("alert").textContent).toBe("");
  });
});

describe("alertsEnabled", () => {
  it("is false until the user is known, and follows the flag after", () => {
    expect(alertsEnabled(null)).toBe(false);
    expect(alertsEnabled(ALERT_ME(true) as never)).toBe(true);
    expect(alertsEnabled(ALERT_ME(false) as never)).toBe(false);
  });
});
