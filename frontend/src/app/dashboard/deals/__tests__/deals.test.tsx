import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const nav = { search: "" };
vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard/deals",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
  useSearchParams: () => new URLSearchParams(nav.search),
}));

import DealsPage from "../page";
import { datesLine, parsePercent, shortError, splitExplanation } from "../_desk/model";
import { ToastProvider } from "../../../../components/Toast";
import type { Deal, Decision, Me } from "../../../../lib/types";
import { bluefin, lantern, marginList, northwind } from "../../__tests__/fixtures";

// --- fixtures ---------------------------------------------------------------------------------------------

const SALES: Me = { email: "sales@aurva.example", customer_id: "t_1", role: "deal_desk" };
const FINANCE: Me = { email: "finance@aurva.example", customer_id: "t_1", role: "finance_admin" };
const FINANCE_2: Me = { email: "cfo@aurva.example", customer_id: "t_1", role: "finance_admin" };

const BLOCKED_SENTENCE =
  "Bluefin Health's calls cost $0.125/min over the last 30 days. At your 25% floor the lowest price you can charge is $0.167/min. This discount would charge $0.106/min.";

const bluefinTen: Decision = {
  allowed: false,
  rule: "R1",
  cost_micros_per_min: 125_000,
  min_price_micros_per_min: 166_667,
  price_micros_per_min: 105_702,
  margin_bps_after: -1826,
  volume_minutes: 40120,
  basis_source: "trailing_30d",
  explanation: BLOCKED_SENTENCE,
};

const lanternThirty: Decision = {
  allowed: true,
  rule: "R1",
  cost_micros_per_min: 45_000,
  min_price_micros_per_min: 60_000,
  price_micros_per_min: 76_988,
  margin_bps_after: 4155,
  volume_minutes: 60050,
  basis_source: "trailing_30d",
  explanation: "Allowed. Lantern Retail would pay $0.077/min, above your minimum of $0.060/min.",
};

const bluefinPremium: Decision = {
  ...bluefinTen,
  allowed: true,
  price_micros_per_min: 183_000,
  margin_bps_after: 3169,
  explanation: "Allowed. Bluefin Health would pay $0.183/min, above your minimum of $0.167/min.",
};

const baseDeal: Deal = {
  id: "deal_1",
  end_customer_id: "ec_bluefin",
  customer: "Bluefin Health",
  kind: "discount",
  params: { percent_off: 10, duration: "once" },
  status: "override_pending",
  requested_by: SALES.email,
  requester_kind: "user",
  decision: bluefinTen,
  approver: null,
  override_reason: null,
  stripe_object_id: null,
  last_error: null,
  effective_at: null,
  notice_due_at: null,
  created_at: "2026-12-10T14:02:00+00:00",
};

const pendingDeal: Deal = baseDeal;

// Noon UTC, so the calendar day is the same in every test-runner time zone from UTC−11 to UTC+11.
const JAN_10_2027 = 1799582400;
const DEC_27_2026 = 1798372800;

// --- API stub keyed by "METHOD /path" ---------------------------------------------------------------------

type Reply = { status?: number; body: unknown };
/** A function route may answer later (a Promise), to hold a request in flight. */
type Route = Reply | ((body: unknown) => Reply | Promise<Reply>);

const LIST = "GET /api/v1/margin/customers";
const DEALS = "GET /api/v1/deals";
const ME = "GET /api/v1/auth/me";
const EVALUATE = "POST /api/v1/deals/evaluate";
const SUBMIT = "POST /api/v1/deals";
const PLANS = "GET /api/v1/plans";

const STANDARD_PLAN = {
  plan_key: "standard",
  name: "Standard",
  platform_fee_cents: 50_000,
  tiers: [
    { up_to: 10_000, unit_amount_micros: 120_000 },
    { up_to: 50_000, unit_amount_micros: 100_000 },
    { up_to: null, unit_amount_micros: 90_000 },
  ],
};
const PREMIUM_PLAN = {
  plan_key: "premium",
  name: "Premium",
  platform_fee_cents: 50_000,
  tiers: [
    { up_to: 10_000, unit_amount_micros: 180_000 },
    { up_to: 50_000, unit_amount_micros: 160_000 },
    { up_to: null, unit_amount_micros: 140_000 },
  ],
};

function mockApi(routes: Record<string, Route>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = (init?.method ?? "GET").toUpperCase();
    const path = String(input).replace(/\?.*$/, "");
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    const entry = routes[`${method} ${path}`];
    const reply = await (typeof entry === "function" ? entry(body) : entry ?? { status: 404, body: { detail: "Not Found" } });
    const status = reply.status ?? 200;
    return { ok: status < 400, status, headers: new Headers(), json: async () => reply.body };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** A reply the test resolves when it chooses. */
function deferred() {
  let resolve!: (reply: Reply) => void;
  const promise = new Promise<Reply>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

/** Answer each call to a route with the next of these replies, in order. */
function inOrder(replies: (Reply | Promise<Reply>)[]): () => Reply | Promise<Reply> {
  let i = 0;
  return () => replies[Math.min(i++, replies.length - 1)];
}

const toastText = () => document.querySelector(".toasts")?.textContent ?? "";
const fail = (status: number, message: string): Reply => ({ status, body: { error: { code: "http_error", message } } });

function callsTo(fetchMock: ReturnType<typeof mockApi>, key: string): unknown[] {
  const [method, path] = key.split(" ");
  return fetchMock.mock.calls
    .filter(([input, init]) => String(input).replace(/\?.*$/, "") === path && (init?.method ?? "GET").toUpperCase() === method)
    .map(([, init]) => (typeof init?.body === "string" ? JSON.parse(init.body) : undefined));
}

function routes(overrides: Record<string, Route> = {}): Record<string, Route> {
  return {
    [LIST]: { body: marginList([bluefin, lantern, northwind]) },
    [DEALS]: { body: { items: [], pending: [] } },
    [ME]: { body: SALES },
    [PLANS]: { body: { plans: [STANDARD_PLAN, PREMIUM_PLAN] } },
    ...overrides,
  };
}

/** Let pending fetches and state updates settle (fake timers: no real time passes). */
async function flush() {
  await act(async () => {
    for (let i = 0; i < 20; i++) await Promise.resolve();
  });
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
  await flush();
}

async function renderPage(search = "") {
  nav.search = search;
  render(
    <ToastProvider>
      <DealsPage />
    </ToastProvider>,
  );
  await flush();
}

const percentInput = () => screen.getByLabelText("Percent off") as HTMLInputElement;
const submitButton = () => screen.getByRole("button", { name: /^(Apply discount|Schedule change|Request override)$/ });

function typePercent(value: string) {
  fireEvent.change(percentInput(), { target: { value } });
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  nav.search = "";
});

// --- tests ------------------------------------------------------------------------------------------------

describe("Deal Desk (S3)", () => {
  it("debounces the live verdict: typing 10 for Bluefin evaluates once after 300 ms and shows the blocked math", async () => {
    const api = mockApi(routes({ [EVALUATE]: { body: bluefinTen } }));
    await renderPage("?customer=ec_bluefin&kind=discount");

    expect((screen.getByLabelText("Customer") as HTMLSelectElement).value).toBe("ec_bluefin");
    typePercent("1");
    await advance(100);
    typePercent("10");
    await advance(299);
    expect(callsTo(api, EVALUATE)).toHaveLength(0);

    await advance(1);
    expect(callsTo(api, EVALUATE)).toEqual([{ end_customer_id: "ec_bluefin", kind: "discount", percent_off: 10 }]);
    expect(screen.getByRole("heading", { name: "Blocked by margin floor" })).toBeTruthy();
    expect(screen.getByText(BLOCKED_SENTENCE)).toBeTruthy();
    expect(submitButton().textContent).toBe("Request override");
    expect(screen.getByText("Price after discount")).toBeTruthy();
  });

  it("never evaluates an invalid percent (0 or 101) and says why", async () => {
    const api = mockApi(routes({ [EVALUATE]: { body: bluefinTen } }));
    await renderPage("?customer=ec_bluefin&kind=discount");

    typePercent("0");
    await advance(400);
    expect(callsTo(api, EVALUATE)).toHaveLength(0);
    expect(percentInput().getAttribute("aria-invalid")).toBe("true");
    expect(screen.getAllByText("Use a whole number from 1 to 100.").length).toBeGreaterThan(0);

    typePercent("101");
    await advance(400);
    expect(callsTo(api, EVALUATE)).toHaveLength(0);
    expect(screen.getByRole("heading", { name: "Waiting for a valid request" })).toBeTruthy();
    expect(submitButton().getAttribute("aria-disabled")).toBe("true");
  });

  it("Lantern 30%: the button reads Apply discount and submitting shows a Coupon applied toast", async () => {
    const applied: Deal = {
      ...baseDeal,
      id: "deal_7",
      end_customer_id: "ec_lantern",
      customer: "Lantern Retail",
      params: { percent_off: 30, duration: "once" },
      status: "applied",
      decision: lanternThirty,
      stripe_object_id: "coupon_LR30",
    };
    const api = mockApi(routes({ [EVALUATE]: { body: lanternThirty }, [SUBMIT]: { body: applied } }));
    await renderPage("?customer=ec_lantern");

    typePercent("30");
    await advance(300);
    expect(screen.getByRole("heading", { name: "Allowed" })).toBeTruthy();
    expect(submitButton().textContent).toBe("Apply discount");

    fireEvent.click(submitButton());
    await flush();
    expect(callsTo(api, SUBMIT)).toEqual([
      { end_customer_id: "ec_lantern", kind: "discount", percent_off: 30, duration: "once" },
    ]);
    const toasts = document.querySelector(".toasts") as HTMLElement;
    expect(toasts.textContent).toContain("Coupon applied to Lantern Retail's next invoice");
    expect(toasts.textContent).toContain("coupon_LR30");

    // The same request can't be sent twice by accident, but a different duration is a new request.
    expect(submitButton().getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(screen.getByRole("radio", { name: "Every invoice" }));
    expect(submitButton().getAttribute("aria-disabled")).toBeNull();
    expect(callsTo(api, EVALUATE)).toHaveLength(1); // duration doesn't change the verdict
  });

  it("Request override records the blocked deal, then asks a finance admin", async () => {
    const blocked: Deal = { ...baseDeal, id: "deal_9", status: "blocked" };
    const api = mockApi(
      routes({
        [EVALUATE]: { body: bluefinTen },
        [SUBMIT]: { body: blocked },
        "POST /api/v1/deals/deal_9/override-request": { body: { ...blocked, status: "override_pending" } },
      }),
    );
    await renderPage("?customer=ec_bluefin");

    typePercent("10");
    await advance(300);
    fireEvent.click(submitButton());
    await flush();

    expect(callsTo(api, SUBMIT)).toHaveLength(1);
    expect(callsTo(api, "POST /api/v1/deals/deal_9/override-request")).toHaveLength(1);
    expect(document.querySelector(".toasts")?.textContent).toContain("Override requested");
  });

  it("surfaces the backend's message when Stripe rejects the change (502)", async () => {
    mockApi(
      routes({
        [EVALUATE]: { body: lanternThirty },
        [SUBMIT]: { status: 502, body: { error: { code: "http_error", message: "Stripe rejected the change" } } },
      }),
    );
    await renderPage("?customer=ec_lantern");
    typePercent("30");
    await advance(300);
    fireEvent.click(submitButton());
    await flush();
    expect(document.querySelector(".toasts")?.textContent).toContain("Stripe rejected the change");
  });

  it("Change plan: Bluefin → Premium is allowed, then shows the effective and notice dates from the deal (unix seconds)", async () => {
    const scheduled: Deal = {
      ...baseDeal,
      id: "deal_3",
      kind: "reprice",
      params: { plan_key: "premium" },
      status: "applied",
      decision: bluefinPremium,
      stripe_object_id: "sub_sched_123",
      effective_at: JAN_10_2027,
      notice_due_at: DEC_27_2026,
    };
    const api = mockApi(routes({ [EVALUATE]: { body: bluefinPremium }, [SUBMIT]: { body: scheduled } }));
    await renderPage("?customer=ec_bluefin&kind=reprice");

    await advance(300);
    expect(callsTo(api, EVALUATE)).toEqual([{ end_customer_id: "ec_bluefin", kind: "reprice", plan_key: "premium" }]);
    expect(screen.getByRole("heading", { name: "Allowed" })).toBeTruthy();
    expect(submitButton().textContent).toBe("Schedule change");
    // The current plan is not a choice.
    const standard = screen.getByRole("radio", { name: /Standard/ });
    expect(standard.getAttribute("aria-disabled")).toBe("true");

    fireEvent.click(submitButton());
    await flush();
    expect(callsTo(api, SUBMIT)).toEqual([{ end_customer_id: "ec_bluefin", kind: "reprice", plan_key: "premium" }]);
    const verdict = screen.getByRole("region", { name: "Allowed" });
    expect(within(verdict).getByText("Takes effect Jan 10 (next period). Customer notice due Dec 27.")).toBeTruthy();
  });

  it("R-48: each plan shows its tiers and platform fee from /plans", async () => {
    mockApi(routes({ [EVALUATE]: { body: bluefinPremium } }));
    await renderPage("?customer=ec_bluefin&kind=reprice");

    const premium = screen.getByRole("radio", { name: /Premium/ });
    expect(premium.textContent).toContain("first 10,000 min @ $0.180 · next 40,000 min @ $0.160 · after that @ $0.140");
    expect(premium.textContent).toContain("+ $500/month platform fee");
    const standard = screen.getByRole("radio", { name: /Standard/ });
    expect(standard.textContent).toContain("first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090");
    expect(standard.textContent).toContain("Current");
  });

  it("R-48: the plan choices come from /plans, not a fixed list", async () => {
    const enterprise = {
      plan_key: "enterprise",
      name: "Enterprise",
      platform_fee_cents: 250_000,
      tiers: [
        { up_to: 100_000, unit_amount_micros: 110_000 },
        { up_to: null, unit_amount_micros: 80_000 },
      ],
    };
    const api = mockApi(
      routes({ [PLANS]: { body: { plans: [STANDARD_PLAN, enterprise] } }, [EVALUATE]: { body: bluefinPremium } }),
    );
    await renderPage("?customer=ec_bluefin&kind=reprice");

    const names = screen.getAllByRole("radio", { name: /Standard|Premium|Enterprise/ }).map((r) => r.querySelector(".po-name")?.textContent);
    expect(names).toEqual(["Standard", "Enterprise"]);
    expect(screen.getByRole("radio", { name: /Enterprise/ }).textContent).toContain(
      "first 100,000 min @ $0.110 · after that @ $0.080",
    );
    expect(screen.getByRole("radio", { name: /Enterprise/ }).textContent).toContain("+ $2,500/month platform fee");
    await advance(300);
    expect(callsTo(api, EVALUATE)).toEqual([{ end_customer_id: "ec_bluefin", kind: "reprice", plan_key: "enterprise" }]);
  });

  it("as a deal-desk user, Approve once is disabled with the finance-only tooltip", async () => {
    mockApi(routes({ [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } } }));
    await renderPage();

    const approve = screen.getByRole("button", { name: /^Approve once/ });
    expect(approve.getAttribute("aria-disabled")).toBe("true");
    expect(approve.getAttribute("data-tip")).toBe("Only finance admins can approve overrides.");
    fireEvent.click(approve);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("treats a user without a role as deal desk (approve stays disabled)", async () => {
    mockApi(
      routes({
        [ME]: { body: { email: FINANCE.email, customer_id: "t_1" } },
        [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } },
      }),
    );
    await renderPage();
    const approve = screen.getByRole("button", { name: /^Approve once/ });
    expect(approve.getAttribute("data-tip")).toBe("Only finance admins can approve overrides.");
  });

  it("the requester cannot approve their own override", async () => {
    const own: Deal = { ...pendingDeal, requested_by: FINANCE.email };
    mockApi(routes({ [ME]: { body: FINANCE }, [DEALS]: { body: { items: [own], pending: [own] } } }));
    await renderPage();
    const approve = screen.getByRole("button", { name: /^Approve once/ });
    expect(approve.getAttribute("aria-disabled")).toBe("true");
    expect(approve.getAttribute("data-tip")).toBe("Another finance admin must approve this.");
  });

  it("the requester of the override cannot approve an API-key deal, and a click sends nothing", async () => {
    const keyed: Deal = { ...pendingDeal, requested_by: "api:crm", requester_kind: "api", decision: { ...bluefinTen, override_requested_by: FINANCE.email } };
    const api = mockApi(routes({ [ME]: { body: FINANCE }, [DEALS]: { body: { items: [keyed], pending: [keyed] } } }));
    await renderPage();
    const approve = screen.getByRole("button", { name: /^Approve once/ });
    expect(approve.getAttribute("aria-disabled")).toBe("true");
    expect(approve.getAttribute("data-tip")).toBe("Another finance admin must approve this.");
    fireEvent.click(approve);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.mock.calls.some((c) => String(c[1]?.method) === "POST")).toBe(false);
  });

  it("another finance admin approves once with a reason of at least 10 characters", async () => {
    const overridden: Deal = { ...pendingDeal, status: "overridden", approver: FINANCE_2.email, stripe_object_id: "coupon_BH10" };
    const api = mockApi(
      routes({
        [ME]: { body: FINANCE_2 },
        [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } },
        "POST /api/v1/deals/deal_1/approve": { body: overridden },
      }),
    );
    await renderPage();

    fireEvent.click(screen.getByRole("button", { name: /^Approve once/ }));
    const dialog = screen.getByRole("dialog", { name: "Approve override for Bluefin Health" });
    expect(within(dialog).getByText("Applies to the next invoice only, then expires.")).toBeTruthy();
    const reason = within(dialog).getByLabelText(/Reason/) as HTMLTextAreaElement;
    expect(document.activeElement).toBe(reason);
    const confirm = within(dialog).getByRole("button", { name: "Approve once" });
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeTruthy();
    expect(confirm.getAttribute("aria-disabled")).toBe("true");
    expect(within(dialog).getByText("0 / 10")).toBeTruthy();

    fireEvent.change(reason, { target: { value: "too short" } });
    fireEvent.click(confirm);
    await flush();
    expect(callsTo(api, "POST /api/v1/deals/deal_1/approve")).toHaveLength(0);

    fireEvent.change(reason, { target: { value: "Two-year renewal signed" } });
    expect(within(dialog).getByText("23 / 10")).toBeTruthy();
    expect(confirm.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(confirm);
    await flush();

    expect(callsTo(api, "POST /api/v1/deals/deal_1/approve")).toEqual([{ reason: "Two-year renewal signed" }]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.querySelector(".toasts")?.textContent).toContain("Override approved");
    // The request has left the list, so focus goes to its heading rather than to a vanished button.
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Pending approvals" }));
  });

  it("the approve dialog keeps focus inside, closes on Escape and returns focus to the opener", async () => {
    mockApi(routes({ [ME]: { body: FINANCE_2 }, [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } } }));
    await renderPage();

    const opener = screen.getByRole("button", { name: /^Approve once/ });
    opener.focus();
    fireEvent.click(opener);
    const dialog = screen.getByRole("dialog");
    const approveBtn = within(dialog).getByRole("button", { name: "Approve once" });
    approveBtn.focus();
    fireEvent.keyDown(approveBtn, { key: "Tab" });
    expect(dialog.contains(document.activeElement)).toBe(true);

    fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /^Approve once/ }));
  });

  it("shows the backend's 403 inside the dialog and keeps it open", async () => {
    mockApi(
      routes({
        [ME]: { body: FINANCE_2 },
        [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } },
        "POST /api/v1/deals/deal_1/approve": {
          status: 403,
          body: { error: { code: "http_error", message: "Another finance admin must approve this." } },
        },
      }),
    );
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: /^Approve once/ }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText(/Reason/), { target: { value: "Two-year renewal signed" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Approve once" }));
    await flush();
    expect(within(dialog).getByRole("alert").textContent).toContain("Another finance admin must approve this.");
  });

  it("shows an AI agent chip for agent-originated requests", async () => {
    const agentDeal: Deal = { ...pendingDeal, id: "deal_4", requester_kind: "agent", requested_by: "agent:mcp" };
    mockApi(routes({ [DEALS]: { body: { items: [agentDeal], pending: [agentDeal] } } }));
    await renderPage();

    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).getByText("AI agent")).toBeTruthy();
    const pending = screen.getByRole("region", { name: "Pending approvals" });
    expect(within(pending).getByText("AI agent")).toBeTruthy();
  });

  it("M10: the pending count pill pairs its label with an icon", async () => {
    mockApi(routes({ [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } } }));
    await renderPage();

    const pending = screen.getByRole("region", { name: "Pending approvals" });
    const pill = within(pending).getByText("1 waiting").closest(".pill") as HTMLElement;
    expect(pill.textContent).toBe("1 waiting");
    expect(pill.querySelector("svg.ic")).toBeTruthy();
  });

  it("a failed deal shows a short error line and Retry calls /deals/{id}/retry", async () => {
    const failed: Deal = {
      ...baseDeal,
      id: "deal_8",
      end_customer_id: "ec_lantern",
      customer: "Lantern Retail",
      params: { percent_off: 30, duration: "forever" },
      status: "failed",
      decision: lanternThirty,
      last_error: "Request req_abc123: No such subscription: 'sub_123'",
    };
    const api = mockApi(
      routes({
        [DEALS]: { body: { items: [failed], pending: [] } },
        "POST /api/v1/deals/deal_8/retry": { body: { ...failed, status: "applied", last_error: null, stripe_object_id: "coupon_LR30" } },
      }),
    );
    await renderPage();

    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).getByText("Failed")).toBeTruthy();
    expect(within(history).getByText(/No such subscription: 'sub_123'/)).toBeTruthy();
    expect(within(history).queryByText(/req_abc123/)).toBeNull();

    fireEvent.click(within(history).getByRole("button", { name: /^Retry/ }));
    await flush();
    expect(callsTo(api, "POST /api/v1/deals/deal_8/retry")).toHaveLength(1);
  });

  describe("quotes", () => {
    const withQuotes = (on: boolean): Me => ({
      ...SALES,
      tenant: { features: { cancel_at_source: false, usage_alerts: false, quotes: on } } as Me["tenant"],
    });
    const applied: Deal = {
      ...baseDeal,
      id: "deal_q",
      status: "applied",
      decision: bluefinPremium,
      stripe_object_id: "coupon_BF10",
    };

    it("an applied deal shows Create quote; clicking POSTs and the row then links Quote PDF", async () => {
      const api = mockApi(
        routes({
          [ME]: { body: withQuotes(true) },
          [DEALS]: { body: { items: [applied], pending: [] } },
          "POST /api/v1/deals/deal_q/quote": {
            body: { ...applied, stripe_quote_id: "qt_1", quote_pdf_url: "/api/v1/deals/deal_q/quote/pdf" },
          },
        }),
      );
      await renderPage();
      const history = screen.getByRole("table", { name: "Request history" });
      expect(within(history).queryByRole("link", { name: /Quote PDF/ })).toBeNull();
      fireEvent.click(within(history).getByRole("button", { name: /^Create quote/ }));
      await flush();
      expect(callsTo(api, "POST /api/v1/deals/deal_q/quote")).toHaveLength(1);
      const link = within(history).getByRole("link", { name: /^Quote PDF/ }) as HTMLAnchorElement;
      expect(link.getAttribute("href")).toBe("/api/v1/deals/deal_q/quote/pdf");
      expect(link.getAttribute("target")).toBe("_blank");
      expect(link.getAttribute("rel")).toBe("noopener noreferrer");
      expect(within(history).queryByRole("button", { name: /^Create quote/ })).toBeNull();
    });

    it("a deal that already has a quote shows only the link", async () => {
      const quoted = { ...applied, status: "overridden", stripe_quote_id: "qt_1", quote_pdf_url: "/api/v1/deals/deal_q/quote/pdf" };
      mockApi(routes({ [ME]: { body: withQuotes(true) }, [DEALS]: { body: { items: [quoted], pending: [] } } }));
      await renderPage();
      const history = screen.getByRole("table", { name: "Request history" });
      expect(within(history).getByRole("link", { name: /^Quote PDF/ })).toBeTruthy();
      expect(within(history).queryByRole("button", { name: /^Create quote/ })).toBeNull();
    });

    it("blocked rows have no Create quote button", async () => {
      const blocked: Deal = { ...applied, id: "deal_b", status: "blocked" };
      mockApi(routes({ [ME]: { body: withQuotes(true) }, [DEALS]: { body: { items: [blocked], pending: [] } } }));
      await renderPage();
      expect(screen.queryByRole("button", { name: /Create quote/ })).toBeNull();
    });

    it("flag off hides the button", async () => {
      mockApi(routes({ [ME]: { body: withQuotes(false) }, [DEALS]: { body: { items: [applied], pending: [] } } }));
      await renderPage();
      expect(screen.queryByRole("button", { name: /Create quote/ })).toBeNull();
    });

    it("a failed create shows the backend message", async () => {
      mockApi(
        routes({
          [ME]: { body: withQuotes(true) },
          [DEALS]: { body: { items: [applied], pending: [] } },
          "POST /api/v1/deals/deal_q/quote": fail(409, "Only applied changes can be quoted."),
        }),
      );
      await renderPage();
      fireEvent.click(screen.getByRole("button", { name: /^Create quote/ }));
      await flush();
      expect(toastText()).toContain("Only applied changes can be quoted.");
    });

    it("two clicks before React re-renders create one quote", async () => {
      const api = mockApi(
        routes({
          [ME]: { body: withQuotes(true) },
          [DEALS]: { body: { items: [applied], pending: [] } },
          "POST /api/v1/deals/deal_q/quote": {
            body: { ...applied, stripe_quote_id: "qt_1", quote_pdf_url: "/api/v1/deals/deal_q/quote/pdf" },
          },
        }),
      );
      await renderPage();
      const button = screen.getByRole("button", { name: /^Create quote/ });
      await act(async () => {
        button.click();
        button.click();
      });
      await flush();
      expect(callsTo(api, "POST /api/v1/deals/deal_q/quote")).toHaveLength(1);
    });

    it("says a plan without Stripe prices can't be quoted yet (409)", async () => {
      mockApi(
        routes({
          [ME]: { body: withQuotes(true) },
          [DEALS]: { body: { items: [applied], pending: [] } },
          "POST /api/v1/deals/deal_q/quote": fail(409, "The plan has no Stripe prices yet."),
        }),
      );
      await renderPage();
      fireEvent.click(screen.getByRole("button", { name: /^Create quote/ }));
      await flush();
      expect(toastText()).toContain("Couldn't create the quote");
      expect(toastText()).toContain("The plan has no Stripe prices yet.");
    });

    it("a 502 from Stripe is shown with its message", async () => {
      mockApi(
        routes({
          [ME]: { body: withQuotes(true) },
          [DEALS]: { body: { items: [applied], pending: [] } },
          "POST /api/v1/deals/deal_q/quote": fail(502, "Stripe couldn't create the quote."),
        }),
      );
      await renderPage();
      fireEvent.click(screen.getByRole("button", { name: /^Create quote/ }));
      await flush();
      expect(toastText()).toContain("Stripe couldn't create the quote.");
    });
  });

  it("an interrupted (applying) override can only be retried by a finance admin", async () => {
    const applying: Deal = { ...pendingDeal, id: "deal_5", status: "applying", approver: FINANCE.email };
    mockApi(routes({ [DEALS]: { body: { items: [applying], pending: [] } } }));
    await renderPage();
    await advance(31_000);

    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).getByText("Applying…")).toBeTruthy();
    const retry = within(history).getByRole("button", { name: /^Retry/ });
    expect(retry.getAttribute("aria-disabled")).toBe("true");
  });

  it("I4: a deal that is applying right now shows only the Applying… pill, no Interrupted line or Retry", async () => {
    const applying: Deal = { ...baseDeal, id: "deal_6", status: "applying", decision: lanternThirty };
    mockApi(routes({ [DEALS]: { body: { items: [applying], pending: [] } } }));
    await renderPage();

    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).getByText("Applying…")).toBeTruthy();
    expect(within(history).queryByText("Interrupted before Stripe confirmed.")).toBeNull();
    expect(within(history).queryByRole("button", { name: /^Retry/ })).toBeNull();

    // Still applying 29 s later (polls keep answering applying): still no Retry.
    await advance(29_000);
    expect(within(history).queryByRole("button", { name: /^Retry/ })).toBeNull();
  });

  it("I4: a deal still applying after 30 s is interrupted and offers Retry", async () => {
    const applying: Deal = { ...baseDeal, id: "deal_6", status: "applying", decision: lanternThirty };
    const api = mockApi(
      routes({
        [DEALS]: { body: { items: [applying], pending: [] } },
        "POST /api/v1/deals/deal_6/retry": { body: { ...applying, status: "applied", stripe_object_id: "coupon_LR30" } },
      }),
    );
    await renderPage();
    await advance(31_000);

    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).getByText("Applying…")).toBeTruthy();
    expect(within(history).getByText("Interrupted before Stripe confirmed.")).toBeTruthy();
    const retry = within(history).getByRole("button", { name: /^Retry/ });
    expect(retry.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(retry);
    await flush();
    expect(callsTo(api, "POST /api/v1/deals/deal_6/retry")).toHaveLength(1);
  });

  it("I4: each applying deal gets its own 30 s, counted from when the page first saw it applying", async () => {
    const first: Deal = { ...baseDeal, id: "deal_6", status: "applying", decision: lanternThirty };
    const second: Deal = { ...baseDeal, id: "deal_7", customer: "Northwind Insurance", status: "applying", decision: lanternThirty };
    mockApi(routes({ [DEALS]: inOrder([{ body: { items: [first], pending: [] } }, { body: { items: [second, first], pending: [] } }]) }));
    await renderPage();
    await advance(3_000); // the next poll brings the second deal
    const history = screen.getByRole("table", { name: "Request history" });
    const retryFor = (customer: string) => within(history).getByRole("row", { name: new RegExp(customer) }).querySelector(".hist-fix button");
    expect(retryFor("Northwind Insurance")).toBeNull();

    // Nothing answers from now on: only the page's timers move the rows on.
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => undefined)));
    await advance(27_500); // 30.5 s after the first, 27.5 s after the second
    expect(retryFor("Bluefin Health")).toBeTruthy();
    expect(retryFor("Northwind Insurance")).toBeNull();
    await advance(3_000); // 30.5 s after the second
    expect(retryFor("Northwind Insurance")).toBeTruthy();
  });

  it("I4: Retry shows up at 30 s even without a new poll answer to re-render the row", async () => {
    const applying: Deal = { ...baseDeal, id: "deal_6", status: "applying", decision: lanternThirty };
    mockApi(routes({ [DEALS]: { body: { items: [applying], pending: [] } } }));
    await renderPage();
    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).queryByRole("button", { name: /^Retry/ })).toBeNull();

    // From now on every request hangs: nothing answers, so only the page's own timer can reveal Retry.
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => undefined)));
    await advance(30_500);
    expect(within(history).getByRole("button", { name: /^Retry/ })).toBeTruthy();
  });

  it("announces the verdict politely once per change, not on every evaluation", async () => {
    mockApi(routes({ [EVALUATE]: (body) => ({ body: (body as { end_customer_id: string }).end_customer_id === "ec_lantern" ? lanternThirty : bluefinTen }) }));
    await renderPage("?customer=ec_bluefin");

    const region = document.getElementById("deal-announcer") as HTMLElement;
    expect(region.getAttribute("aria-live")).toBe("polite");
    // Every time the region's text becomes a new non-empty value (including the same sentence after a clear)
    // a screen reader would speak it.
    const seen: string[] = [];
    let last = region.textContent ?? "";
    const observer = new MutationObserver(() => {
      const text = region.textContent ?? "";
      if (text && text !== last) seen.push(text);
      last = text;
    });
    observer.observe(region, { childList: true, characterData: true, subtree: true });

    typePercent("10");
    await advance(300);
    typePercent("12");
    await advance(300);
    expect(seen).toEqual(["Verdict for Bluefin Health: Blocked by margin floor."]);

    fireEvent.change(screen.getByLabelText("Customer"), { target: { value: "ec_lantern" } });
    await advance(300);
    observer.disconnect();
    expect(seen).toEqual([
      "Verdict for Bluefin Health: Blocked by margin floor.",
      "Verdict for Lantern Retail: Allowed.",
    ]);
  });

  it("in shadow mode a blocked discount reads Would be blocked, with the shadow note, and still applies", async () => {
    mockApi(
      routes({
        [LIST]: { body: marginList([bluefin, lantern], { policy: { floor_bps: 2500, enforcement_mode: "shadow" } }) },
        [EVALUATE]: { body: bluefinTen },
      }),
    );
    await renderPage("?customer=ec_bluefin");
    typePercent("10");
    await advance(300);

    expect(screen.getByRole("heading", { name: "Would be blocked (shadow mode)" })).toBeTruthy();
    expect(screen.getByText("Shadow mode: applied anyway, recorded for review.")).toBeTruthy();
    expect(submitButton().textContent).toBe("Apply discount");
  });

  it("a blocked discount offers a plan change instead, which re-checks as a reprice", async () => {
    const api = mockApi(
      routes({
        [EVALUATE]: (body) => ({ body: (body as { kind: string }).kind === "reprice" ? bluefinPremium : bluefinTen }),
      }),
    );
    await renderPage("?customer=ec_bluefin");
    typePercent("10");
    await advance(300);

    fireEvent.click(screen.getByRole("button", { name: "Try a plan change instead" }));
    expect(document.activeElement?.textContent).toBe("Change plan");
    await advance(300);
    expect(callsTo(api, EVALUATE).at(-1)).toEqual({ end_customer_id: "ec_bluefin", kind: "reprice", plan_key: "premium" });
    expect(screen.getByRole("heading", { name: "Allowed" })).toBeTruthy();
    expect(submitButton().textContent).toBe("Schedule change");
  });

  it("shows the default-cost note apart from the verdict sentence", async () => {
    const note = "Not enough call history for Bluefin Health (120 min). Using your default cost of $0.060/min.";
    mockApi(
      routes({
        [EVALUATE]: {
          body: {
            ...lanternThirty,
            basis_source: "default",
            volume_minutes: 120,
            explanation: `Allowed. Bluefin Health would pay $0.150/min, above your minimum of $0.080/min. ${note}`,
          },
        },
      }),
    );
    await renderPage("?customer=ec_bluefin");
    typePercent("5");
    await advance(300);

    expect(screen.getByText("Allowed. Bluefin Health would pay $0.150/min, above your minimum of $0.080/min.")).toBeTruthy();
    expect(screen.getByText(note)).toBeTruthy();
    expect(screen.getByText("default cost (not enough call history)")).toBeTruthy();
  });
});

// --- R-49: stale responses, 409/422 recovery, focus trap ---------------------------------------------------

const APPROVE = "POST /api/v1/deals/deal_1/approve";
const RETRY = "POST /api/v1/deals/deal_8/retry";

const bluefinFive: Decision = {
  ...bluefinTen,
  allowed: true,
  price_micros_per_min: 175_000,
  margin_bps_after: 2857,
  explanation: "Allowed. Bluefin Health would pay $0.175/min, above your minimum of $0.167/min.",
};

const failedDeal: Deal = {
  ...baseDeal,
  id: "deal_8",
  end_customer_id: "ec_lantern",
  customer: "Lantern Retail",
  params: { percent_off: 30, duration: "forever" },
  status: "failed",
  decision: lanternThirty,
  last_error: "Request req_abc123: No such subscription: 'sub_123'",
};

describe("Deal Desk hardening (R-49)", () => {
  it("keeps the newest verdict when an older evaluation answers last", async () => {
    const older = deferred();
    const newer = deferred();
    const api = mockApi(routes({ [EVALUATE]: inOrder([older.promise, newer.promise]) }));
    await renderPage("?customer=ec_bluefin");

    typePercent("5");
    await advance(300);
    typePercent("10");
    await advance(300);
    expect(callsTo(api, EVALUATE)).toEqual([
      { end_customer_id: "ec_bluefin", kind: "discount", percent_off: 5 },
      { end_customer_id: "ec_bluefin", kind: "discount", percent_off: 10 },
    ]);

    // B (10%) answers first, then A (5%) arrives late: A must not replace B.
    await act(async () => newer.resolve({ body: bluefinTen }));
    await flush();
    expect(screen.getByRole("heading", { name: "Blocked by margin floor" })).toBeTruthy();
    await act(async () => older.resolve({ body: bluefinFive }));
    await flush();

    expect(screen.getByRole("heading", { name: "Blocked by margin floor" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Allowed" })).toBeNull();
    expect(screen.getByText(BLOCKED_SENTENCE)).toBeTruthy();
    expect(screen.getByText("Bluefin Health · 10% off · next invoice only")).toBeTruthy();
    expect(submitButton().textContent).toBe("Request override");
    expect(submitButton().getAttribute("aria-disabled")).toBeNull();
    expect(document.getElementById("deal-announcer")?.textContent).toBe("Verdict for Bluefin Health: Blocked by margin floor.");
  });

  it.each([
    [409, "Idempotency-Key was already used with a different request"],
    [422, "percent_off must be an integer between 1 and 100"],
  ])("submit refused with %i: the backend's message in a toast, one request per click, and the button recovers", async (status, message) => {
    const pending = deferred();
    const applied: Deal = { ...baseDeal, id: "deal_7", customer: "Lantern Retail", status: "applied", decision: lanternThirty };
    const api = mockApi(routes({ [EVALUATE]: { body: lanternThirty }, [SUBMIT]: inOrder([pending.promise, { body: applied }]) }));
    await renderPage("?customer=ec_lantern");
    typePercent("30");
    await advance(300);

    fireEvent.click(submitButton());
    fireEvent.click(submitButton());
    await flush();
    expect(callsTo(api, SUBMIT)).toHaveLength(1);
    expect(submitButton().className).toContain("is-loading");

    await act(async () => pending.resolve(fail(status, message)));
    await flush();
    expect(toastText()).toContain("Couldn't apply the discount");
    expect(toastText()).toContain(message);
    expect(submitButton().className).not.toContain("is-loading");
    expect(submitButton().getAttribute("aria-disabled")).toBeNull();
    expect(submitButton().textContent).toBe("Apply discount");

    fireEvent.click(submitButton());
    await flush();
    expect(callsTo(api, SUBMIT)).toHaveLength(2);
    expect(toastText()).toContain("Discount applied");
  });

  it("approve refused with 422: the message stays in the dialog with the reason, one request per click, and Approve once recovers", async () => {
    const pending = deferred();
    const api = mockApi(
      routes({
        [ME]: { body: FINANCE_2 },
        [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } },
        [APPROVE]: inOrder([pending.promise, fail(422, "Reason must be at least 10 characters")]),
      }),
    );
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: /^Approve once/ }));
    const dialog = screen.getByRole("dialog", { name: "Approve override for Bluefin Health" });
    const reason = within(dialog).getByLabelText(/Reason/) as HTMLTextAreaElement;
    fireEvent.change(reason, { target: { value: "Two-year renewal signed" } });
    const confirm = within(dialog).getByRole("button", { name: "Approve once" });

    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await flush();
    expect(callsTo(api, APPROVE)).toHaveLength(1);
    expect(confirm.getAttribute("aria-disabled")).toBe("true");

    await act(async () => pending.resolve(fail(422, "Reason must be at least 10 characters")));
    await flush();
    expect(screen.getByRole("dialog")).toBe(dialog);
    expect(within(dialog).getByRole("alert").textContent).toBe("Reason must be at least 10 characters");
    expect(reason.value).toBe("Two-year renewal signed");
    expect(confirm.className).not.toContain("is-loading");
    expect(confirm.getAttribute("aria-disabled")).toBeNull();

    fireEvent.click(confirm);
    await flush();
    expect(callsTo(api, APPROVE)).toEqual([{ reason: "Two-year renewal signed" }, { reason: "Two-year renewal signed" }]);
  });

  it("approve refused with 409 (someone else handled it): the dialog closes, the toast says why, and focus lands on the list", async () => {
    const pending = deferred();
    const api = mockApi(
      routes({
        [ME]: { body: FINANCE_2 },
        [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } },
        [APPROVE]: () => pending.promise,
      }),
    );
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: /^Approve once/ }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText(/Reason/), { target: { value: "Two-year renewal signed" } });
    const confirm = within(dialog).getByRole("button", { name: "Approve once" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await flush();
    expect(callsTo(api, APPROVE)).toHaveLength(1);

    await act(async () => pending.resolve(fail(409, "Deal is not awaiting override approval")));
    await flush();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toastText()).toContain("Couldn't approve the override");
    expect(toastText()).toContain("Deal is not awaiting override approval");
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Pending approvals" }));
    // The list's Approve once is usable again (the next poll drops the request if it was handled).
    expect(screen.getByRole("button", { name: /^Approve once/ }).getAttribute("aria-disabled")).toBeNull();
    expect(callsTo(api, APPROVE)).toHaveLength(1);
  });

  it.each([
    [409, "Only failed or interrupted changes can be retried"],
    [422, "duration must be 'once' or 'forever'"],
  ])("Retry refused with %i: the backend's message in a toast, one request per click, and Retry recovers", async (status, message) => {
    const pending = deferred();
    const api = mockApi(routes({ [DEALS]: { body: { items: [failedDeal], pending: [] } }, [RETRY]: () => pending.promise }));
    await renderPage();
    const history = screen.getByRole("table", { name: "Request history" });
    const retry = () => within(history).getByRole("button", { name: /^(Retry|Retrying…)/ });

    fireEvent.click(retry());
    fireEvent.click(retry());
    await flush();
    expect(callsTo(api, RETRY)).toHaveLength(1);
    expect(retry().getAttribute("aria-disabled")).toBe("true");
    expect(retry().textContent).toContain("Retrying…");

    await act(async () => pending.resolve(fail(status, message)));
    await flush();
    expect(toastText()).toContain("Couldn't retry the change");
    expect(toastText()).toContain(message);
    expect(retry().getAttribute("aria-disabled")).toBeNull();
    expect(retry().textContent).toContain("Retry");
    expect(retry().textContent).not.toContain("Retrying…");

    fireEvent.click(retry());
    await flush();
    expect(callsTo(api, RETRY)).toHaveLength(2);
  });

  it("the approve dialog wraps Tab from its last control to its first, and Shift+Tab from the first to the last", async () => {
    mockApi(routes({ [ME]: { body: FINANCE_2 }, [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } } }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: /^Approve once/ }));
    const dialog = screen.getByRole("dialog");
    const reason = within(dialog).getByLabelText(/Reason/);
    const approveBtn = within(dialog).getByRole("button", { name: "Approve once" });
    const tab = (shiftKey = false) => fireEvent.keyDown(document.activeElement as Element, { key: "Tab", shiftKey });
    expect(document.activeElement).toBe(reason);

    approveBtn.focus();
    tab();
    expect(document.activeElement).toBe(reason);
    tab(true);
    expect(document.activeElement).toBe(approveBtn);
    // Focus that escaped the dialog is pulled back in.
    screen.getByRole("heading", { name: "Pending approvals" }).focus();
    tab();
    expect(document.activeElement).toBe(reason);
  });
});

// --- Task 19 / 21 minors ---------------------------------------------------------------------------------

const bluefinStandardBlocked: Decision = {
  ...bluefinTen,
  price_micros_per_min: 150_000,
  margin_bps_after: 1667,
  explanation: "Bluefin Health's calls cost $0.125/min over the last 30 days. At your 25% floor the lowest price you can charge is $0.167/min. This plan would charge $0.150/min.",
};
const REPRICE_HINT = "Plan changes below the floor can't be overridden. Choose another plan or a smaller change.";
const OVERRIDE_HINT = "Sends the request to a finance admin. Nothing changes in Stripe until it is approved.";

describe("Deal Desk polish (Task 19/21 minors)", () => {
  it("announces the approve reason's length once typing pauses, not on every keystroke", async () => {
    mockApi(routes({ [ME]: { body: FINANCE_2 }, [DEALS]: { body: { items: [pendingDeal], pending: [pendingDeal] } } }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: /^Approve once/ }));
    const dialog = screen.getByRole("dialog");
    const reason = within(dialog).getByLabelText(/Reason/);
    const live = dialog.querySelector('[aria-live="polite"]') as HTMLElement;
    expect(live).toBeTruthy();
    expect(live.textContent).toBe("");

    fireEvent.change(reason, { target: { value: "too short" } });
    expect(within(dialog).getByText("9 / 10")).toBeTruthy();
    await advance(999);
    expect(live.textContent).toBe("");
    await advance(1);
    expect(live.textContent).toBe("1 more character needed.");

    fireEvent.change(reason, { target: { value: "Two" } });
    await advance(500);
    fireEvent.change(reason, { target: { value: "Two-year renewal signed" } });
    await advance(500);
    expect(live.textContent).toBe("1 more character needed.");
    await advance(500);
    expect(live.textContent).toBe("Reason is long enough.");
  });

  it("a click on Schedule change for a blocked plan change says why (announced and flagged), and sends nothing", async () => {
    const api = mockApi(routes({ [EVALUATE]: { body: bluefinStandardBlocked } }));
    await renderPage("?customer=ec_bluefin&kind=reprice");
    await advance(300);
    expect(screen.getByRole("heading", { name: "Blocked by margin floor" })).toBeTruthy();

    const submit = submitButton();
    expect(submit.textContent).toBe("Schedule change");
    expect(submit.getAttribute("aria-disabled")).toBe("true");
    const hint = screen.getByText(REPRICE_HINT);
    expect(submit.getAttribute("aria-describedby")).toBe(hint.id);
    expect(hint.className).not.toContain("hint-flag");

    fireEvent.click(submit);
    await flush();
    expect(callsTo(api, SUBMIT)).toHaveLength(0);
    expect(document.getElementById("deal-announcer")?.textContent).toBe(REPRICE_HINT);
    const flagged = document.getElementById(submitButton().getAttribute("aria-describedby")!)!;
    expect(flagged.textContent).toBe(REPRICE_HINT);
    expect(flagged.className).toContain("hint-flag");

    // A different request starts clean: still blocked, so the hint shows, but it isn't flagged until clicked.
    fireEvent.change(screen.getByLabelText("Customer"), { target: { value: "ec_lantern" } });
    await advance(300);
    expect(callsTo(api, EVALUATE).at(-1)).toMatchObject({ end_customer_id: "ec_lantern", kind: "reprice" });
    const next = document.getElementById(submitButton().getAttribute("aria-describedby")!)!;
    expect(next.textContent).toBe(REPRICE_HINT);
    expect(next.className).not.toContain("hint-flag");
  });

  it("keeps the submit label and hint steady while a changed request is re-checked", async () => {
    const recheck = deferred();
    mockApi(routes({ [EVALUATE]: inOrder([{ body: bluefinTen }, recheck.promise]) }));
    await renderPage("?customer=ec_bluefin");
    typePercent("10");
    await advance(300);
    expect(submitButton().textContent).toBe("Request override");
    expect(screen.getByText(OVERRIDE_HINT)).toBeTruthy();

    // Typing, the debounce and the request in flight: same label, same hint, no "Checking…" swap.
    typePercent("12");
    await flush();
    expect(submitButton().textContent).toBe("Request override");
    expect(screen.getByText(OVERRIDE_HINT)).toBeTruthy();
    expect(screen.queryByText("Checking against your floor…", { selector: ".form-foot *" })).toBeNull();
    await advance(300);
    expect(submitButton().textContent).toBe("Request override");
    expect(screen.getByText(OVERRIDE_HINT)).toBeTruthy();
    expect(submitButton().getAttribute("aria-disabled")).toBe("true"); // nothing is sent on a stale verdict

    await act(async () => recheck.resolve({ body: { ...bluefinTen, price_micros_per_min: 103_000 } }));
    await flush();
    expect(submitButton().getAttribute("aria-disabled")).toBeNull();
    expect(screen.getByText(OVERRIDE_HINT)).toBeTruthy();
  });

  it("still says it is checking for the very first verdict, and after switching request type", async () => {
    const first = deferred();
    mockApi(routes({ [EVALUATE]: inOrder([first.promise, { body: bluefinPremium }]) }));
    await renderPage("?customer=ec_bluefin");
    typePercent("10");
    await advance(300);
    expect(screen.getByText("Checking against your floor…", { selector: ".form-foot *" })).toBeTruthy();
    await act(async () => first.resolve({ body: bluefinTen }));
    await flush();
    expect(screen.getByText(OVERRIDE_HINT)).toBeTruthy();

    // A discount verdict says nothing about a plan change.
    fireEvent.click(screen.getByRole("radio", { name: "Change plan" }));
    await flush();
    expect(screen.getByText("Checking against your floor…", { selector: ".form-foot *" })).toBeTruthy();
    expect(screen.queryByText(REPRICE_HINT)).toBeNull();
    await advance(300);
    expect(screen.getByText("Creates a Stripe subscription schedule for the next period.")).toBeTruthy();
  });

  it.each([
    ["deal desk", SALES],
    ["finance admin", FINANCE],
  ])("offers Request override on a blocked discount to a signed-in %s (the server allows every signed-in role)", async (_label, user) => {
    const blocked: Deal = { ...baseDeal, id: "deal_9", status: "blocked", requested_by: "agent:mcp", requester_kind: "agent" };
    mockApi(routes({ [ME]: { body: user }, [DEALS]: { body: { items: [blocked], pending: [] } } }));
    await renderPage();
    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).getByRole("button", { name: /^Request override/ }).getAttribute("aria-disabled")).toBeNull();
  });

  it("doesn't offer Request override until it knows who is signed in", async () => {
    const blocked: Deal = { ...baseDeal, id: "deal_9", status: "blocked" };
    const api = mockApi(
      routes({
        [ME]: { status: 401, body: { error: { code: "request_error", message: "Dashboard session is no longer valid" } } },
        [DEALS]: { body: { items: [blocked], pending: [] } },
      }),
    );
    await renderPage();
    const history = screen.getByRole("table", { name: "Request history" });
    expect(within(history).getByText("Blocked")).toBeTruthy();
    expect(within(history).queryByRole("button", { name: /^Request override/ })).toBeNull();
    expect(callsTo(api, "POST /api/v1/deals/deal_9/override-request")).toHaveLength(0);
  });

  it("with no plans there is no Change plan option, and a plan-change link falls back to a discount", async () => {
    const api = mockApi(routes({ [PLANS]: { body: { plans: [] } } }));
    await renderPage("?customer=ec_bluefin&kind=reprice");
    await advance(300);

    expect(screen.queryByRole("radio", { name: "Change plan" })).toBeNull();
    expect(screen.getByText("Add a second plan to offer plan changes.")).toBeTruthy();
    expect(screen.queryByText(/already on the only plan/)).toBeNull();
    expect(callsTo(api, EVALUATE)).toHaveLength(0);
  });

  it("with one plan Change plan is hidden and the sentence says why", async () => {
    mockApi(routes({ [PLANS]: { body: { plans: [STANDARD_PLAN] } } }));
    await renderPage("?customer=ec_bluefin&kind=reprice");
    await advance(300);
    expect(screen.queryByRole("radio", { name: "Change plan" })).toBeNull();
    expect(screen.getByRole("radio", { name: "Discount" })).toBeTruthy();
    expect(screen.getByText("Add a second plan to offer plan changes.")).toBeTruthy();
  });

  it("with two plans Change plan is offered and there is no sentence", async () => {
    mockApi(routes({}));
    await renderPage();
    await advance(300);
    expect(screen.getByRole("radio", { name: "Change plan" })).toBeTruthy();
    expect(screen.queryByText("Add a second plan to offer plan changes.")).toBeNull();
  });
});

describe("Deal Desk helpers", () => {
  it("shortens Stripe errors without request ids", () => {
    expect(shortError("Request req_9Xy: No such coupon: 'c_1'")).toBe("Stripe didn't apply it: No such coupon: 'c_1'");
    expect(shortError(null)).toBe("Stripe didn't confirm the change.");
    expect(shortError(`Request req_1: ${"x".repeat(200)}`).length).toBeLessThan(120);
  });

  it("words effective and notice dates from unix seconds", () => {
    expect(datesLine({ effective_at: JAN_10_2027, notice_due_at: DEC_27_2026 })).toBe(
      "Takes effect Jan 10 (next period). Customer notice due Dec 27.",
    );
    expect(datesLine({ effective_at: JAN_10_2027, notice_due_at: null })).toBe("Takes effect Jan 10 (next period).");
    expect(datesLine({ effective_at: null, notice_due_at: null })).toBeNull();
  });

  it("accepts only whole percents from 1 to 100", () => {
    expect(["", "0", "101", "1.5", "-3", "abc"].map((v) => parsePercent(v).ok)).toEqual([false, false, false, false, false, false]);
    expect(["1", "30", " 100 "].map((v) => parsePercent(v).ok)).toEqual([true, true, true]);
  });
});

describe("splitExplanation (final fixes)", () => {
  it("splits off a token company's usage-history note as it does Aurva's call-history note", () => {
    const usage = "Not enough usage history for Contoso Law (120 tokens). Using your default cost of $0.060/1K tokens.";
    expect(splitExplanation(`Contoso Law's usage costs $0.060/1K tokens over the last 30 days. ${usage}`)).toEqual({
      main: "Contoso Law's usage costs $0.060/1K tokens over the last 30 days.",
      note: usage,
    });
    const call = "Not enough call history for Bluefin Health (120 min). Using your default cost of $0.060/min.";
    expect(splitExplanation(`Allowed. ${call}`)).toEqual({ main: "Allowed.", note: call });
    expect(splitExplanation("Allowed.")).toEqual({ main: "Allowed.", note: null });
  });
});
