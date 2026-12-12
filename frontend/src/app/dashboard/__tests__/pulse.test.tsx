import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard",
  useRouter: () => ({ push, replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
  useParams: () => ({}),
}));

import MarginPulsePage from "../page";
import { Icon } from "../../../components/Icon";
import { ToastProvider } from "../../../components/Toast";
import { clock, day } from "../../../lib/format";
import type { MarginSnapshot } from "../../../lib/types";
import { bluefin, harbor, lantern, marginList, mockApi, northwind, sequence } from "./fixtures";

const LIST = "/api/v1/margin/customers";

function renderPage(ui: ReactNode = <MarginPulsePage />) {
  return render(<ToastProvider>{ui}</ToastProvider>);
}

/** Data rows of the customers table (skips the header row). */
async function dataRows() {
  const table = await screen.findByRole("table", { name: /Customers this period/ });
  return within(table).getAllByRole("row").slice(1);
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  push.mockReset();
});

describe("Margin Pulse (S1)", () => {
  it("lists customers worst margin first with Bluefin Health below floor", async () => {
    mockApi({ [LIST]: { body: marginList([lantern, northwind, bluefin]) } });
    renderPage();

    const rows = await dataRows();
    expect(rows[0].textContent).toContain("Bluefin Health");
    expect(rows[0].textContent).toContain("Below floor");
    expect(rows.map((r) => r.querySelector("th")?.textContent)).toEqual([
      expect.stringContaining("Bluefin Health"),
      expect.stringContaining("Lantern Retail"),
      expect.stringContaining("Northwind Insurance"),
    ]);
    const marginHeader = screen.getByRole("columnheader", { name: /Margin/ });
    expect(marginHeader.getAttribute("aria-sort")).toBe("ascending");
    expect(screen.getByRole("heading", { level: 1, name: "Margin Pulse" })).toBeTruthy();
    // Hero and tiles come from the API totals (R-25: nothing hardcoded).
    expect(screen.getByText("37.0%")).toBeTruthy();
    expect(screen.getByText("1 of 3")).toBeTruthy();
  });

  it("shows the below-floor alert strip with a Review link to the customer", async () => {
    mockApi({ [LIST]: { body: marginList([bluefin, lantern, northwind]) } });
    renderPage();

    const strip = await screen.findByRole("group", { name: "Floor alert" });
    expect(strip.querySelector("p")?.textContent).toBe("Bluefin Health is below your 25% floor (−6.4%).");
    const review = within(strip).getByRole("link", { name: "Review" });
    expect(review.getAttribute("href")).toBe("/dashboard/customers/ec_bluefin");
  });

  it("names the worst below-floor customer and counts the rest", async () => {
    const worse: MarginSnapshot = { ...lantern, name: "Lantern Retail", margin_bps: -1210, status: "below_floor" };
    mockApi({ [LIST]: { body: marginList([bluefin, worse, northwind]) } });
    renderPage();

    const strip = await screen.findByRole("group", { name: "Floor alert" });
    expect(strip.querySelector("p")?.textContent).toBe("Lantern Retail and 1 more are below your 25% floor (−12.1%).");
    expect(within(strip).getByRole("link", { name: "Review" }).getAttribute("href")).toBe("/dashboard/customers/ec_lantern");
  });

  it("shows the empty state with Open setup when there are no calls", async () => {
    mockApi({ [LIST]: { body: marginList([]) } });
    renderPage();

    expect(await screen.findByText("No calls yet.")).toBeTruthy();
    expect(screen.getByText("Send your first call record and MarginPulse starts tracking margin within seconds. Just looking around? Load sample data to fill this screen in one click.")).toBeTruthy();
    expect(document.querySelector(".hero-sub")!.textContent).toBe("No calls this period yet");
    expect(screen.getByRole("link", { name: "Open setup" }).getAttribute("href")).toBe("/dashboard/setup");
    expect(screen.queryByRole("group", { name: "Floor alert" })).toBeNull();
  });

  it("shows Paused — retrying in 5s when the API cannot be reached", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    renderPage();

    expect(await screen.findByText("Paused — retrying in 5s")).toBeTruthy();
  });

  it("R-13: a customer with no usage shows No usage yet, dashes, sorts last and never raises the alert", async () => {
    mockApi({ [LIST]: { body: marginList([harbor, northwind, lantern]) } });
    renderPage();

    const rows = await dataRows();
    const last = rows[rows.length - 1];
    expect(last.textContent).toContain("Harbor Telecare");
    expect(last.textContent).toContain("No usage yet");
    expect(last.textContent).toContain("—");
    expect(within(last).getByRole("img", { name: "No margin yet, floor 25%" })).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Floor alert" })).toBeNull();

    // Still last when sorted by name or flipped to descending margin.
    const u = userEvent.setup();
    await u.click(screen.getByRole("button", { name: "Customer" }));
    expect(screen.getByRole("columnheader", { name: /Customer/ }).getAttribute("aria-sort")).toBe("ascending");
    let names = (await dataRows()).map((r) => r.querySelector("th")?.textContent ?? "");
    expect(names[0]).toContain("Lantern Retail");
    expect(names[names.length - 1]).toContain("Harbor Telecare");

    await u.click(screen.getByRole("button", { name: "Margin" }));
    await u.click(screen.getByRole("button", { name: "Margin" }));
    expect(screen.getByRole("columnheader", { name: /Margin/ }).getAttribute("aria-sort")).toBe("descending");
    names = (await dataRows()).map((r) => r.querySelector("th")?.textContent ?? "");
    expect(names[0]).toContain("Northwind Insurance");
    expect(names[names.length - 1]).toContain("Harbor Telecare");
  });

  it("announces a floor crossing once in the polite live region, never on every poll", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    const atRisk: MarginSnapshot = { ...bluefin, margin_bps: 2810, status: "at_risk" };
    const recovered: MarginSnapshot = { ...bluefin, margin_bps: 3020, status: "healthy" };
    mockApi({
      [LIST]: sequence([
        marginList([atRisk, lantern]),
        marginList([bluefin, lantern]),
        marginList([bluefin, lantern]),
        marginList([recovered, lantern]),
      ]),
    });
    renderPage();

    await screen.findByText("At risk");
    const live = document.getElementById("pulse-announcer")!;
    expect(live.getAttribute("aria-live")).toBe("polite");
    expect(live.textContent).toBe("");
    const seen: string[] = [];
    const observer = new MutationObserver(() => seen.push(live.textContent ?? ""));
    observer.observe(live, { childList: true, characterData: true, subtree: true });

    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    await waitFor(() => expect(live.textContent).toBe("Bluefin Health is now below your 25% floor (−6.4%)."));

    await act(async () => { await vi.advanceTimersByTimeAsync(3000); }); // still below floor: nothing new to say
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); }); // back above the floor
    await waitFor(() => expect(live.textContent).toBe("Bluefin Health is back above your 25% floor (30.2%)."));
    observer.disconnect();

    const distinct = seen.filter((text, i) => text !== seen[i - 1]);
    expect(distinct).toEqual([
      "Bluefin Health is now below your 25% floor (−6.4%).",
      "Bluefin Health is back above your 25% floor (30.2%).",
    ]);
    expect(document.querySelectorAll('[aria-live="polite"]#pulse-announcer').length).toBe(1);
  });

  it("does not announce a customer that is already below the floor when the page loads", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    const fetchMock = mockApi({ [LIST]: { body: marginList([bluefin, lantern]) } });
    renderPage();

    await screen.findByRole("group", { name: "Floor alert" });
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(document.getElementById("pulse-announcer")!.textContent).toBe("");
  });

  it("opens the customer when a row is clicked", async () => {
    mockApi({ [LIST]: { body: marginList([bluefin, lantern]) } });
    renderPage();

    const rows = await dataRows();
    await userEvent.setup().click(within(rows[1]).getByText("59.1%"));
    expect(push).toHaveBeenCalledWith("/dashboard/customers/ec_lantern");
    expect(within(rows[1]).getByRole("link", { name: "Open Lantern Retail" }).getAttribute("href")).toBe(
      "/dashboard/customers/ec_lantern",
    );
  });

  it("shows the cost mix per customer and the latest calls", async () => {
    mockApi({ [LIST]: { body: marginList([bluefin, lantern, northwind, harbor]) } });
    renderPage();

    expect(await screen.findByRole("img", { name: /^Bluefin Health cost \$0\.125\/min: STT \$0\.010\/min \(8%\)/ })).toBeTruthy();
    expect(screen.queryByRole("img", { name: /^Harbor Telecare cost/ })).toBeNull();
    const calls = screen.getByRole("list", { name: "Latest calls, newest first" });
    expect(within(calls).getAllByRole("listitem")[0].textContent).toContain("Bluefin Health");
    // The fixture's offset-less SQLite time is UTC, not the viewer's local time.
    const utc = "2026-12-10T14:02:00Z";
    expect(within(calls).getAllByRole("listitem")[0].querySelector("time")?.textContent).toBe(`${day(utc)} · ${clock(utc)}`);
  });
});

describe("Margin Pulse (Task 16): unit-aware labels", () => {
  const TOKENS = { unit: "tokens" as const, per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" };
  const acme: MarginSnapshot = {
    ...lantern,
    end_customer_id: "ec_acme",
    external_ref: "cc_acme",
    name: "Acme Legal",
    minutes: 1_000_000,
    price_micros_per_min: 12_000,
    cost_micros_per_min: 8_000,
    cost_mix_micros_per_min: { llm: 5_000, embedding: 3_000 },
  };

  it("a tokens company reads $0.012/1K tokens and 1,000,000 tokens", async () => {
    mockApi({ [LIST]: { body: marginList([acme], { unit: TOKENS }) } });
    renderPage();

    const rows = await dataRows();
    expect(rows[0].textContent).toContain("$0.012/1K tokens");
    expect(rows[0].textContent).toContain("$0.008/1K tokens");
    expect(rows[0].textContent).toContain("1,000,000");
    expect(screen.getByRole("columnheader", { name: /^Tokens/ })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: /^Price\/1K tokens/ })).toBeTruthy();
    expect(document.querySelector(".hero-sub")!.textContent).toContain("1,000,000 tokens");
    expect(screen.getByText("Billable tokens this period")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Cost per 1K tokens by component" })).toBeTruthy();
    expect(screen.getByRole("img", { name: /^Acme Legal cost \$0\.008\/1K tokens: llm \$0\.005\/1K tokens \(63%\), embedding/ })).toBeTruthy();
  });

  it("C1: a tokens company sending only llm gets an llm legend and table, never STT · LLM · TTS · Telephony", async () => {
    const llmOnly: MarginSnapshot = { ...acme, cost_mix_micros_per_min: { llm: 8_000 } };
    mockApi({ [LIST]: { body: marginList([llmOnly], { unit: TOKENS }) } });
    renderPage();

    const legend = await screen.findByRole("list", { name: "Cost components" });
    expect(legend.textContent).toBe("llm");
    await userEvent.click(screen.getByRole("button", { name: "Table view" }));
    const table = screen.getByRole("table", { name: "Cost per 1K tokens by component, this period" });
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Customer", "llm", "Total"]);
    expect(document.body.textContent).not.toContain("Telephony");
  });

  it("C1: Aurva keeps the four voice components in the legend", async () => {
    mockApi({ [LIST]: { body: marginList([bluefin, lantern]) } });
    renderPage();
    expect((await screen.findByRole("list", { name: "Cost components" })).textContent).toBe("STT · LLM · TTS · Telephony");
  });

  it("Aurva (no unit in the payload) keeps its minutes labels", async () => {
    mockApi({ [LIST]: { body: marginList([bluefin, lantern]) } });
    renderPage();

    const rows = await dataRows();
    expect(rows[0].textContent).toContain("$0.125");
    expect(screen.getByRole("columnheader", { name: /^Price\/min/ })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: /^Minutes/ })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Cost per minute by component" })).toBeTruthy();
    expect(document.querySelector(".hero-sub")!.textContent).toContain("min ·");
  });
});

describe("Margin Pulse (batch 2): non-minute usage wording", () => {
  const TOKENS = { unit: "tokens" as const, per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" };
  const acme: MarginSnapshot = { ...lantern, end_customer_id: "ec_acme", external_ref: "cc_acme", name: "Acme Legal", minutes: 1, price_micros_per_min: 12_000, cost_micros_per_min: 8_000, cost_mix_micros_per_min: { llm: 5_000, embedding: 3_000 } };

  it("tokens: Latest usage, singular 1 token in the hero, tile and ticker", async () => {
    const list = marginList([acme], { unit: TOKENS });
    list.latest_calls = [{ call_id: "u1", customer: "Acme Legal", started_at: "2026-12-10T14:02:00", billable_minutes: 1, cost_total_micros: 1000 }];
    mockApi({ [LIST]: { body: list } });
    renderPage();
    expect(await screen.findByRole("heading", { name: "Latest usage" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Latest calls" })).toBeNull();
    expect(screen.getByRole("list", { name: "Latest usage, newest first" })).toBeTruthy();
    expect(document.querySelector(".hero-sub")!.textContent).toContain("1 token ·");
    expect(document.querySelector(".hero-sub")!.textContent).not.toContain("1 tokens");
    expect(document.querySelector(".ticker li")!.textContent).toContain("1 token");
    expect(document.querySelector(".ticker li")!.textContent).not.toContain("1 tokens");
  });

  it("tokens: empty cost mix says usage event", async () => {
    const idle = marginList([harbor], { unit: TOKENS });
    idle.latest_calls = [{ call_id: "u1", customer: "Harbor Telecare", started_at: "2026-12-10T14:02:00", billable_minutes: 3, cost_total_micros: 0 }];
    mockApi({ [LIST]: { body: idle } });
    renderPage();
    expect(await screen.findByText("Cost mix appears after the first usage event.")).toBeTruthy();
  });

  it("Aurva keeps Latest calls and the first call wording", async () => {
    mockApi({ [LIST]: { body: marginList([bluefin, lantern]) } });
    renderPage();
    expect(await screen.findByRole("heading", { name: "Latest calls" })).toBeTruthy();
    cleanup();
    const idle = marginList([harbor]);
    idle.latest_calls = [{ call_id: "c1", customer: "Harbor Telecare", started_at: "2026-12-10T14:02:00", billable_minutes: 3, cost_total_micros: 0 }];
    mockApi({ [LIST]: { body: idle } });
    renderPage();
    expect(await screen.findByText("Cost mix appears after the first call.")).toBeTruthy();
  });
});

describe("Margin Pulse (final fixes): a token company's first numbers", () => {
  const TOKENS = { unit: "tokens" as const, per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" };
  // 40,000 tokens at $0.002/1K bill $0.08; the snippet's costs are $0.056.
  const first: MarginSnapshot = {
    ...lantern, end_customer_id: "ec_contoso", external_ref: "contoso", name: "Contoso Law", minutes: 40_000,
    revenue_cents: 8, cost_micros: 56_000, price_micros_per_min: 2_000, cost_micros_per_min: 1_400, margin_bps: 3000,
    status: "healthy", cost_mix_micros_per_min: { llm: 1_190, embedding: 210 },
  };
  const tiles = () => Array.from(document.querySelectorAll(".tile")).map((t) => t.textContent ?? "");

  it("I3: shows cents under $100 so a small total isn't $0 billed · cost $0", async () => {
    mockApi({ [LIST]: { body: marginList([first], { unit: TOKENS }) } });
    renderPage();

    await dataRows();
    expect(document.querySelector(".hero-sub")!.textContent).toBe("40,000 tokens · $0.08 billed so far · cost $0.06");
    expect(tiles().find((t) => t.includes("Revenue"))).toContain("$0.08");
    expect(tiles().find((t) => t.startsWith("Cost"))).toContain("$0.06");
  });

  it("I3: a token company at $100 or more reads whole dollars; Aurva always whole dollars", async () => {
    const big = { ...first, revenue_cents: 1_234_567, cost_micros: 8_700_000_000 };
    mockApi({ [LIST]: { body: marginList([big], { unit: TOKENS }) } });
    renderPage();
    await dataRows();
    expect(document.querySelector(".hero-sub")!.textContent).toBe("40,000 tokens · $12,346 billed so far · cost $8,700");
    cleanup();

    const tiny = { ...bluefin, revenue_cents: 8, cost_micros: 56_000 };
    mockApi({ [LIST]: { body: marginList([tiny]) } });
    renderPage();
    await dataRows();
    expect(document.querySelector(".hero-sub")!.textContent).toBe("40,120 min · $0 billed so far · cost $0");
  });

  it("item 11: no usage yet speaks of usage events, not calls", async () => {
    mockApi({ [LIST]: { body: marginList([], { unit: TOKENS }) } });
    renderPage();

    expect(await screen.findByText("No usage yet.")).toBeTruthy();
    expect(screen.getByText("Send your first usage event and MarginPulse starts tracking margin within seconds.")).toBeTruthy();
    expect(document.querySelector(".hero-sub")!.textContent).toBe("No usage this period yet");
    expect(document.body.textContent).not.toMatch(/call/i);
  });

  it("item 11: the tokens tile has no phone icon; Aurva's minutes tile keeps it", async () => {
    const phone = render(<Icon name="phone" />).container.innerHTML;
    cleanup();
    mockApi({ [LIST]: { body: marginList([first], { unit: TOKENS }) } });
    renderPage();
    await dataRows();
    const tokensTile = Array.from(document.querySelectorAll(".tile")).find((t) => t.textContent?.includes("Tokens"))!;
    expect(tokensTile.querySelector("svg")?.outerHTML).not.toBe(phone);
    cleanup();

    mockApi({ [LIST]: { body: marginList([bluefin]) } });
    renderPage();
    await dataRows();
    const minutesTile = Array.from(document.querySelectorAll(".tile")).find((t) => t.textContent?.includes("Minutes"))!;
    expect(minutesTile.querySelector("svg")?.outerHTML).toBe(phone);
  });
});

describe("Margin Pulse (Task 18): Portal link row action", () => {
  it("a customer row's Portal link POSTs the portal route on click and opens the URL in a new tab", async () => {
    const url = "https://billing.stripe.com/p/session/test_row";
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).replace(/\?.*$/, "");
      const body =
        init?.method === "POST" && path === "/api/v1/customers/ec_bluefin/portal"
          ? { url }
          : path === LIST
            ? marginList([bluefin, lantern])
            : null;
      const status = body ? 200 : 404;
      return { ok: status < 400, status, headers: new Headers(), json: async () => body ?? { detail: "Not Found" } };
    });
    vi.stubGlobal("fetch", fetchMock);
    const open = vi.fn();
    vi.stubGlobal("open", open);
    renderPage();
    const btn = await screen.findByRole("button", { name: "Portal link ↗ for Bluefin Health" });
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/portal"))).toBe(false);
    await userEvent.click(btn);
    const link = await screen.findByRole("link", { name: "Open portal ↗ for Bluefin Health" });
    expect(link.getAttribute("href")).toBe(url);
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(open).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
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

const ALERT = {
  end_customer_id: "ec_bluefin", name: "Acme Client One", threshold_units: 5_000_000, value: 5_000_120,
  triggered_at: 1797100000, message: "Acme Client One passed 5,000,000 tokens this period",
};

function alertApi(opts: { usageAlerts?: boolean; alerts?: unknown[] } = {}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).replace(/\?.*$/, "");
    const body =
      path === LIST ? marginList([bluefin, lantern], { alerts: opts.alerts ?? [ALERT] } as never)
      : path === "/api/v1/auth/me" ? ALERT_ME(opts.usageAlerts ?? true)
      : null;
    const status = body ? 200 : 404;
    return { ok: status < 400, status, headers: new Headers(), json: async () => body ?? { detail: "Not Found" } };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("Margin Pulse (Task 22): usage alert banners", () => {
  afterEach(() => {
    try { window.sessionStorage.clear(); } catch { /* ignore */ }
  });

  it("shows a banner with the alert message and says it is not real time", async () => {
    alertApi();
    renderPage();
    const banner = await screen.findByRole("group", { name: "Usage alert" });
    expect(within(banner).getByText("Acme Client One passed 5,000,000 tokens this period")).toBeTruthy();
    expect(within(banner).queryByText(/real.?time/i)).toBeNull();
  });

  it("dismiss hides the banner, and it stays hidden after a re-render", async () => {
    alertApi();
    const first = renderPage();
    await userEvent.click(await within(await screen.findByRole("group", { name: "Usage alert" })).findByRole("button", { name: /Dismiss/ }));
    expect(screen.queryByRole("group", { name: "Usage alert" })).toBeNull();
    first.unmount();
    renderPage();
    await screen.findByRole("heading", { level: 1, name: "Margin Pulse" });
    await screen.findByRole("table", { name: /Customers this period/ });
    expect(screen.queryByRole("group", { name: "Usage alert" })).toBeNull();
  });

  it("a newer trigger of the same customer is not dismissed", async () => {
    alertApi();
    const first = renderPage();
    await userEvent.click(await within(await screen.findByRole("group", { name: "Usage alert" })).findByRole("button", { name: /Dismiss/ }));
    first.unmount();
    cleanup();
    alertApi({ alerts: [{ ...ALERT, triggered_at: ALERT.triggered_at + 5000 }] });
    renderPage();
    expect(await screen.findByRole("group", { name: "Usage alert" })).toBeTruthy();
  });

  it("flag off: no banner even if the list carries alerts", async () => {
    alertApi({ usageAlerts: false });
    renderPage();
    await screen.findByRole("table", { name: /Customers this period/ });
    await waitFor(() => expect(screen.queryByRole("group", { name: "Usage alert" })).toBeNull());
  });
});
