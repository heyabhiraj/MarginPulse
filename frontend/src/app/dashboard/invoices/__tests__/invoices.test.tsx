import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard/invoices",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
  useSearchParams: () => new URLSearchParams(""),
}));

import InvoicesPage from "../page";
import AuditPage from "../../audit/page";
import { categoryOf, describeEvent } from "../../audit/_audit/model";
import { unitView } from "../../../../lib/units";
import { ToastProvider } from "../../../../components/Toast";
import type { AuditEvent, AuditVerify, Invoice, Me } from "../../../../lib/types";

// --- fixtures ---------------------------------------------------------------------------------------------

const SALES: Me = { email: "sales@aurva.example", customer_id: "t_1", role: "deal_desk" };
const FINANCE: Me = { email: "finance@aurva.example", customer_id: "t_1", role: "finance_admin" };
const NO_ROLE: Me = { email: "old@aurva.example", customer_id: "t_1" };

// Noon UTC, so the calendar day is the same in every test-runner time zone from UTC−11 to UTC+11.
const DEC_10_2026 = 1796904000;
const JAN_10_2027 = 1799582400;

const heldBluefin: Invoice = {
  stripe_invoice_id: "in_b",
  end_customer_id: "ec_bluefin",
  customer: "Bluefin Health",
  period_start: DEC_10_2026,
  period_end: JAN_10_2027,
  status: "held",
  stripe_quantity: 40140,
  ledger_quantity: 40120,
  stripe_amount_cents: 421400,
  expected_amount_cents: 421200,
  correction_cents: 0,
  invoice_total_cents: 471400,
  ledger_cost_micros: 5_015_000_000,
  realized_margin_bps: -638,
  card_last4: null,
  diff_json: { stripe_quantity: 40140, ledger_quantity: 40120, delta_minutes: 20, delta_cents: 200 },
  first_seen_at: "2027-01-10T12:10:00+00:00",
  updated_at: "2027-01-10T12:10:03+00:00",
};

const paidBluefin: Invoice = {
  ...heldBluefin,
  status: "paid",
  correction_cents: -200,
  invoice_total_cents: 471200,
  realized_margin_bps: -643,
  card_last4: "4242",
  diff_json: null,
  updated_at: "2027-01-10T12:11:00+00:00",
};

const paidLantern: Invoice = {
  ...heldBluefin,
  stripe_invoice_id: "in_l",
  end_customer_id: "ec_lantern",
  customer: "Lantern Retail",
  status: "paid",
  stripe_quantity: 60050,
  ledger_quantity: 60050,
  stripe_amount_cents: 610500,
  expected_amount_cents: 610500,
  invoice_total_cents: 660500,
  realized_margin_bps: 5910,
  card_last4: "4242",
  diff_json: null,
};

const CAUSE_MORE = "Stripe has 20 more minutes than your call ledger. No call record backs them.";
const BANNER_ONE = "1 invoice held — nothing is charged until it matches your call ledger.";

// --- API stub keyed by "METHOD /path" ---------------------------------------------------------------------

type Reply = { status?: number; body: unknown };
/** A function route may answer later (a Promise), to hold a request in flight. */
type Route = Reply | ((body: unknown) => Reply | Promise<Reply>);

const INVOICES = "GET /api/v1/invoices";
const ME = "GET /api/v1/auth/me";
const CORRECT = "POST /api/v1/invoices/in_b/correct";
const RELEASE = "POST /api/v1/invoices/in_b/release";
const RECHECK = "POST /api/v1/invoices/in_b/recheck";
const AUDIT = "GET /api/v1/audit";
const VERIFY = "GET /api/v1/audit/verify";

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

/** Request bodies (and full URLs) sent to `METHOD /path`, query string ignored for matching. */
function callsTo(fetchMock: ReturnType<typeof mockApi>, key: string) {
  const [method, path] = key.split(" ");
  return fetchMock.mock.calls
    .filter(([input, init]) => String(input).replace(/\?.*$/, "") === path && (init?.method ?? "GET").toUpperCase() === method)
    .map(([input, init]) => ({ url: String(input), body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined }));
}

const list = (...items: Invoice[]) => ({ body: { items, held_count: items.filter((i) => i.status === "held").length } });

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

async function renderInvoices() {
  render(
    <ToastProvider>
      <InvoicesPage />
    </ToastProvider>,
  );
  await flush();
}

const escape = () => fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
const drawer = () => screen.getByRole("dialog", { name: /Bluefin Health/ });
const openRow = (customer: string) => screen.getByRole("button", { name: `Open verification for ${customer}` });

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-10T15:00:00Z"));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

// --- S4 Invoices ------------------------------------------------------------------------------------------

describe("Invoices (S4)", () => {
  it("shows the hold banner and the Stripe / ledger minutes for a held invoice", async () => {
    mockApi({ [INVOICES]: list(heldBluefin, paidLantern), [ME]: { body: FINANCE } });
    await renderInvoices();

    expect(screen.getByRole("heading", { level: 1, name: "Invoices" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Held invoices" }).textContent).toContain(BANNER_ONE);
    const row = openRow("Bluefin Health").closest("tr")!;
    expect(row.textContent).toContain("40,140 / 40,120");
    expect(row.querySelector(".diff")!.textContent).toBe("differs by +20");
    expect(within(row).getByText("Held")).toBeTruthy();
    expect(within(row).getByText("$4,714.00")).toBeTruthy();
    expect(within(row).getByText("−6.4%")).toBeTruthy();
    const lantern = openRow("Lantern Retail").closest("tr")!;
    expect(within(lantern).getByText("Paid ···4242")).toBeTruthy();
    expect(within(lantern).getByText("59.1%")).toBeTruthy();
  });

  it("pluralises the hold banner", async () => {
    const second = { ...heldBluefin, stripe_invoice_id: "in_x", customer: "Northwind Insurance" };
    mockApi({ [INVOICES]: list(heldBluefin, second), [ME]: { body: FINANCE } });
    await renderInvoices();
    expect(screen.getByRole("group", { name: "Held invoices" }).textContent).toContain(
      "2 invoices held — nothing is charged until it matches your call ledger.",
    );
  });

  it("opens the drawer with the stepper, diff and cause, and applies the correction from delta_cents", async () => {
    let current = heldBluefin;
    const api = mockApi({
      [INVOICES]: () => list(current, paidLantern),
      [ME]: { body: FINANCE },
      [CORRECT]: () => {
        current = paidBluefin;
        return { body: paidBluefin };
      },
    });
    await renderInvoices();

    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();
    expect(within(panel).getByText(CAUSE_MORE)).toBeTruthy();
    expect(within(panel).getByText("Nothing is charged until this invoice matches your call ledger.")).toBeTruthy();
    const steps = within(panel).getByRole("list", { name: "Verification steps" });
    expect(steps.textContent).toContain("Stripe 40,140 · Ledger 40,120 · +20");
    expect(steps.textContent).toContain("Stripe $4,214.00 · Expected $4,212.00 · +$2.00 (usage line)");
    const diff = within(panel).getByRole("table");
    expect(within(diff).getByText("+$2.00")).toBeTruthy();
    expect(panel.textContent).toContain(
      "A correction adds a credit line to this draft invoice: 'Correction: 20 unverified minutes removed (MarginPulse)'. Your customer sees it on the invoice.",
    );

    const apply = within(panel).getByRole("button", { name: "Apply $2.00 correction" });
    expect(apply.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(apply);
    await flush();

    expect(callsTo(api, CORRECT)).toHaveLength(1);
    expect(callsTo(api, CORRECT)[0].url).toBe("/api/v1/invoices/in_b/correct");
    expect(within(drawer()).getByText("Paid ···4242")).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Held invoices" })).toBeNull();
    expect(screen.getByText("Correction applied")).toBeTruthy();
  });

  it("never hardcodes the correction amount", async () => {
    const odd = { ...heldBluefin, diff_json: { ...heldBluefin.diff_json, delta_minutes: 7, delta_cents: 77 } };
    mockApi({ [INVOICES]: list(odd), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    expect(within(drawer()).getByRole("button", { name: "Apply $0.77 correction" })).toBeTruthy();
    expect(within(drawer()).getByText("Stripe has 7 more minutes than your call ledger. No call record backs them.")).toBeTruthy();
  });

  it.each([
    ["sales@ (deal desk)", SALES],
    ["a user with no role (fail safe)", NO_ROLE],
  ])("disables correction and release for %s, with the reason", async (_label, user) => {
    const api = mockApi({ [INVOICES]: list(heldBluefin), [ME]: { body: user } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();

    const apply = within(panel).getByRole("button", { name: "Apply $2.00 correction" });
    const release = within(panel).getByRole("button", { name: "Release without changes" });
    expect(apply.getAttribute("aria-disabled")).toBe("true");
    expect(release.getAttribute("aria-disabled")).toBe("true");
    expect(within(panel).getByText("Only finance admins can apply corrections.")).toBeTruthy();
    expect(within(panel).getByText("Only finance admins can release invoices.")).toBeTruthy();
    expect(apply.getAttribute("data-tip")).toBe("Only finance admins can apply corrections.");

    fireEvent.click(apply);
    fireEvent.click(release);
    await flush();
    expect(callsTo(api, CORRECT)).toHaveLength(0);
    expect(screen.queryByRole("alertdialog")).toBeNull();
    // Recheck is open to everyone.
    expect(within(panel).getByRole("button", { name: "Recheck" }).getAttribute("aria-disabled")).toBeNull();
  });

  it("R-21: an invoice charged outside MarginPulse explains itself and offers no correction", async () => {
    const outside: Invoice = {
      ...heldBluefin,
      card_last4: "4242",
      diff_json: {
        stripe_quantity: 40140,
        ledger_quantity: 40120,
        delta_minutes: 20,
        delta_cents: 200,
        reason: "charged outside MarginPulse before verification",
        stripe_status: "paid",
        card_last4: "4242",
        stripe_payment_failed: true,
      },
    };
    mockApi({ [INVOICES]: list(outside), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();

    expect(within(panel).getByText("Stripe charged this invoice outside MarginPulse before it was verified.")).toBeTruthy();
    expect(within(panel).getByText("Stripe status: paid")).toBeTruthy();
    expect(within(panel).getByText("Stripe reported a failed payment attempt.")).toBeTruthy();
    expect(within(panel).queryByRole("button", { name: /^Apply .* correction$/ })).toBeNull();
    expect(within(panel).queryByText(/A correction adds/)).toBeNull();
    expect(within(panel).getByRole("button", { name: "Recheck" })).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "Release without changes" })).toBeTruthy();
  });

  it("explains a ledger that is ahead of Stripe and usage still on its way", async () => {
    const under: Invoice = {
      ...heldBluefin,
      stripe_quantity: 40100,
      diff_json: { stripe_quantity: 40100, ledger_quantity: 40120, delta_minutes: -20, delta_cents: -200 },
    };
    const waiting: Invoice = {
      ...heldBluefin,
      stripe_invoice_id: "in_w",
      customer: "Lantern Retail",
      status: "waiting",
      diff_json: { pending_batches: 3 },
    };
    mockApi({ [INVOICES]: list(under, waiting), [ME]: { body: FINANCE } });
    await renderInvoices();

    fireEvent.click(openRow("Bluefin Health"));
    expect(
      within(drawer()).getByText("Your call ledger has 20 minutes Stripe didn't bill. They may still be on their way."),
    ).toBeTruthy();
    expect(within(drawer()).getByRole("button", { name: "Apply $2.00 correction" })).toBeTruthy();
    expect(drawer().textContent).toContain("'Correction: 20 unbilled minutes added (MarginPulse)'");
    escape();

    fireEvent.click(openRow("Lantern Retail"));
    const panel = screen.getByRole("dialog", { name: /Lantern Retail/ });
    expect(within(panel).getByText("3 call batches are still on their way to Stripe. Checking again in 30s.")).toBeTruthy();
    expect(within(panel).getByText("Waiting for usage")).toBeTruthy();
  });

  it("releases through a reason dialog over the drawer; Escape closes one layer at a time (R-45)", async () => {
    const api = mockApi({
      [INVOICES]: list(heldBluefin),
      [ME]: { body: FINANCE },
      [RELEASE]: { body: { ...heldBluefin, status: "released", diff_json: { release_reason: "Customer confirmed usage" } } },
    });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));

    const release = within(drawer()).getByRole("button", { name: "Release without changes" });
    release.focus();
    fireEvent.click(release);
    const dialog = screen.getByRole("alertdialog", { name: "Release Bluefin Health's invoice without changes?" });
    const reason = within(dialog).getByLabelText(/Reason for releasing/);
    expect(document.activeElement).toBe(reason);

    escape();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(drawer()).toBeTruthy();
    expect(document.activeElement).toBe(within(drawer()).getByRole("button", { name: "Release without changes" }));

    fireEvent.click(within(drawer()).getByRole("button", { name: "Release without changes" }));
    const again = screen.getByRole("alertdialog");
    const confirm = within(again).getByRole("button", { name: "Release and charge $4,714.00" });
    fireEvent.change(within(again).getByLabelText(/Reason for releasing/), { target: { value: "too short" } });
    expect(confirm.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(confirm);
    await flush();
    expect(callsTo(api, RELEASE)).toHaveLength(0);

    fireEvent.change(within(again).getByLabelText(/Reason for releasing/), {
      target: { value: "  Customer confirmed usage  " },
    });
    fireEvent.click(confirm);
    await flush();
    expect(callsTo(api, RELEASE).map((c) => c.body)).toEqual([{ reason: "Customer confirmed usage" }]);
    expect(screen.queryByRole("alertdialog")).toBeNull();

    escape();
    expect(screen.queryByRole("dialog", { name: /Bluefin Health/ })).toBeNull();
    expect(document.activeElement).toBe(openRow("Bluefin Health"));
  });

  it("returns focus to the invoking row after the list re-rendered under the drawer", async () => {
    let items: Invoice[] = [heldBluefin, paidLantern];
    mockApi({ [INVOICES]: () => list(...items), [ME]: { body: FINANCE } });
    await renderInvoices();

    fireEvent.click(openRow("Bluefin Health"));
    expect(drawer()).toBeTruthy();
    items = [{ ...paidLantern, stripe_invoice_id: "in_new", customer: "Northwind Insurance" }, paidLantern, heldBluefin];
    await advance(5000);
    expect(screen.getAllByRole("button", { name: /^Open verification for / })).toHaveLength(3);

    within(drawer()).getByRole("button", { name: "Close verification detail" }).click();
    await flush();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(openRow("Bluefin Health"));
  });

  it("rechecks and reports the result; shows backend errors from an action", async () => {
    const api = mockApi({
      [INVOICES]: list(heldBluefin),
      [ME]: { body: FINANCE },
      [RECHECK]: { body: heldBluefin },
      [CORRECT]: { status: 409, body: { error: { code: "conflict", message: "The invoice is no longer a draft at Stripe; recheck it" } } },
    });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));

    fireEvent.click(within(drawer()).getByRole("button", { name: "Recheck" }));
    await flush();
    expect(callsTo(api, RECHECK)).toHaveLength(1);
    expect(within(drawer()).getByText("Rechecked just now — still 20 minutes apart.")).toBeTruthy();

    fireEvent.click(within(drawer()).getByRole("button", { name: "Apply $2.00 correction" }));
    await flush();
    expect(within(drawer()).getByRole("alert").textContent).toContain(
      "The invoice is no longer a draft at Stripe; recheck it",
    );
  });

  it("R-52: when only the amount differs, the correction footnote follows the amount, never '0 minutes'", async () => {
    const priceOnly: Invoice = {
      ...heldBluefin,
      stripe_quantity: 40120,
      diff_json: { stripe_quantity: 40120, ledger_quantity: 40120, delta_minutes: 0, delta_cents: 200 },
    };
    mockApi({ [INVOICES]: list(priceOnly), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();

    expect(within(panel).getByRole("button", { name: "Apply $2.00 correction" })).toBeTruthy();
    expect(within(panel).getByText("The minutes match, but Stripe's usage amount is +$2.00 off your plan's price.")).toBeTruthy();
    expect(
      within(panel).getByText(
        "A correction adds a $2.00 credit line to this draft invoice, so the usage amount matches your plan's price. Your customer sees it on the invoice.",
      ),
    ).toBeTruthy();
    expect(panel.textContent).not.toMatch(/\b0 (unverified |unbilled )?minutes/);
  });

  it("R-52: the correction's sign comes from delta_cents — an amount Stripe under-billed adds a line, not a credit", async () => {
    const underPriced: Invoice = {
      ...heldBluefin,
      stripe_quantity: 40120,
      stripe_amount_cents: 421050,
      diff_json: { stripe_quantity: 40120, ledger_quantity: 40120, delta_minutes: 0, delta_cents: -150 },
    };
    mockApi({ [INVOICES]: list(underPriced), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();

    expect(within(panel).getByRole("button", { name: "Apply $1.50 correction" })).toBeTruthy();
    expect(
      within(panel).getByText(
        "A correction adds a $1.50 line to this draft invoice, so the usage amount matches your plan's price. Your customer sees it on the invoice.",
      ),
    ).toBeTruthy();
    expect(panel.textContent).not.toContain("credit line");
    expect(panel.textContent).not.toMatch(/\b0 (unverified |unbilled )?minutes/);
  });

  it("R-52: when minutes and amount disagree in sign, the footnote follows the amount and quotes no minutes", async () => {
    // Stripe has 20 more minutes but charged $2.00 less (e.g. a wrong tier): the correction is a charge, not a credit.
    const mixed: Invoice = {
      ...heldBluefin,
      stripe_amount_cents: 421000,
      diff_json: { stripe_quantity: 40140, ledger_quantity: 40120, delta_minutes: 20, delta_cents: -200 },
    };
    mockApi({ [INVOICES]: list(mixed), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();

    expect(within(panel).getByRole("button", { name: "Apply $2.00 correction" })).toBeTruthy();
    expect(
      within(panel).getByText(
        "A correction adds a $2.00 line to this draft invoice, so the usage amount matches your plan's price. Your customer sees it on the invoice.",
      ),
    ).toBeTruthy();
    expect(panel.textContent).not.toContain("unverified minutes removed");
    expect(panel.textContent).not.toContain("credit line");
  });

  it.each([
    [403, "Only finance admins can do this"],
    [409, "Only held invoices can be corrected or released"],
  ])("R-52: a release refused with %i shows the backend's message in the dialog and keeps the reason", async (status, message) => {
    const api = mockApi({
      [INVOICES]: list(heldBluefin),
      [ME]: { body: FINANCE },
      [RELEASE]: { status, body: { error: { code: status === 403 ? "forbidden" : "conflict", message } } },
    });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    fireEvent.click(within(drawer()).getByRole("button", { name: "Release without changes" }));
    const dialog = screen.getByRole("alertdialog", { name: "Release Bluefin Health's invoice without changes?" });
    const reason = within(dialog).getByLabelText(/Reason for releasing/) as HTMLTextAreaElement;
    fireEvent.change(reason, { target: { value: "Customer confirmed usage" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Release and charge $4,714.00" }));
    await flush();

    expect(callsTo(api, RELEASE).map((c) => c.body)).toEqual([{ reason: "Customer confirmed usage" }]);
    expect(screen.getByRole("alertdialog")).toBe(dialog);
    expect(within(dialog).getByRole("alert").textContent).toBe(message);
    expect(reason.value).toBe("Customer confirmed usage");
    expect(reason.getAttribute("aria-invalid")).toBe("true");
    const confirm = within(dialog).getByRole("button", { name: "Release and charge $4,714.00" });
    expect(confirm.getAttribute("aria-disabled")).toBeNull();
    expect(screen.queryByText("Invoice released")).toBeNull();
  });

  it.each([
    ["a finance admin", FINANCE, true],
    ["sales@ (deal desk)", SALES, false],
    ["a user with no role (fail safe)", NO_ROLE, false],
  ])("R-52: a held invoice charged outside MarginPulse offers no correction to %s; release follows the role", async (_label, user, canRelease) => {
    const outside: Invoice = {
      ...heldBluefin,
      card_last4: "4242",
      diff_json: {
        stripe_quantity: 40140,
        ledger_quantity: 40120,
        delta_minutes: 20,
        delta_cents: 200,
        reason: "charged outside MarginPulse before verification",
        stripe_status: "paid",
      },
    };
    const api = mockApi({ [INVOICES]: list(outside), [ME]: { body: user } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();

    expect(within(panel).queryByRole("button", { name: /^Apply .* correction$/ })).toBeNull();
    expect(within(panel).queryByText(/A correction adds/)).toBeNull();
    expect(within(panel).queryByText("Only finance admins can apply corrections.")).toBeNull();
    const release = within(panel).getByRole("button", { name: "Release without changes" });
    if (canRelease) {
      expect(release.getAttribute("aria-disabled")).toBeNull();
      expect(within(panel).queryByText("Only finance admins can release invoices.")).toBeNull();
    } else {
      expect(release.getAttribute("aria-disabled")).toBe("true");
      const why = within(panel).getByText("Only finance admins can release invoices.");
      expect(release.getAttribute("aria-describedby")).toBe(why.id);
      fireEvent.click(release);
      await flush();
      expect(screen.queryByRole("alertdialog")).toBeNull();
      expect(callsTo(api, RELEASE)).toHaveLength(0);
    }
  });

  it("M7: releasing an invoice Stripe already charged says so — it records the reason and marks it paid, it charges nothing", async () => {
    const outside: Invoice = {
      ...heldBluefin,
      card_last4: "4242",
      diff_json: {
        stripe_quantity: 40140,
        ledger_quantity: 40120,
        delta_minutes: 20,
        delta_cents: 200,
        reason: "charged outside MarginPulse before verification",
        stripe_status: "paid",
      },
    };
    const api = mockApi({
      [INVOICES]: list(outside),
      [ME]: { body: FINANCE },
      [RELEASE]: { body: { ...outside, status: "paid" } },
    });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    fireEvent.click(within(drawer()).getByRole("button", { name: "Release without changes" }));
    const dialog = screen.getByRole("alertdialog");

    expect(within(dialog).getByText("Stripe already charged this invoice; releasing records your reason and marks it paid.")).toBeTruthy();
    expect(dialog.textContent).not.toContain("as Stripe drafted it");
    expect(within(dialog).queryByRole("button", { name: /Release and charge/ })).toBeNull();
    fireEvent.change(within(dialog).getByLabelText(/Reason for releasing/), { target: { value: "Charged by the card on file" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Release and mark paid" }));
    await flush();

    expect(callsTo(api, RELEASE).map((c) => c.body)).toEqual([{ reason: "Charged by the card on file" }]);
    const toasts = document.querySelector(".toasts") as HTMLElement;
    expect(toasts.textContent).toContain("Invoice released");
    expect(toasts.textContent).toContain("Stripe had already charged Bluefin Health; your reason is on the audit trail.");
    expect(toasts.textContent).not.toContain("as Stripe drafted it");
  });

  it("R-52: Escape, Cancel and the backdrop do nothing while a release is in flight; the reason survives", async () => {
    const pending = deferred();
    const api = mockApi({
      [INVOICES]: list(heldBluefin),
      [ME]: { body: FINANCE },
      [RELEASE]: () => pending.promise,
    });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    fireEvent.click(within(drawer()).getByRole("button", { name: "Release without changes" }));
    const dialog = screen.getByRole("alertdialog");
    const reason = within(dialog).getByLabelText(/Reason for releasing/) as HTMLTextAreaElement;
    fireEvent.change(reason, { target: { value: "Customer confirmed usage" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Release and charge $4,714.00" }));
    await flush();
    expect(callsTo(api, RELEASE)).toHaveLength(1);

    const cancel = within(dialog).getByRole("button", { name: "Cancel" });
    expect(cancel.getAttribute("aria-disabled")).toBe("true");
    escape();
    fireEvent.click(cancel);
    fireEvent.click(dialog.parentElement!.querySelector(".backdrop")!);
    await flush();
    expect(screen.getByRole("alertdialog")).toBe(dialog);
    expect(reason.value).toBe("Customer confirmed usage");
    expect(drawer()).toBeTruthy();

    // The refusal lands in the still-open dialog, with the reason ready to send again; Cancel works again.
    await act(async () => {
      pending.resolve({ status: 409, body: { error: { code: "conflict", message: "Only held invoices can be corrected or released" } } });
    });
    await flush();
    expect(within(dialog).getByRole("alert").textContent).toBe("Only held invoices can be corrected or released");
    expect(reason.value).toBe("Customer confirmed usage");
    expect(cancel.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(cancel);
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(callsTo(api, RELEASE)).toHaveLength(1);
  });

  it("shows an empty state when there are no invoices", async () => {
    mockApi({ [INVOICES]: list(), [ME]: { body: FINANCE } });
    await renderInvoices();
    expect(screen.getByText("Nothing to verify yet")).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Held invoices" })).toBeNull();
  });
});

// --- S5 Audit ---------------------------------------------------------------------------------------------

const chain = (calls: Partial<AuditVerify["calls"]>, audit: Partial<AuditVerify["audit"]>): AuditVerify => ({
  calls: { ok: true, length: 31_600, broken_at_id: null, reason: null, ...calls },
  audit: { ok: true, length: 42, broken_at_id: null, reason: null, ...audit },
});

const events: AuditEvent[] = [
  {
    id: 9,
    actor: "system",
    actor_kind: "system",
    action: "invoice.held",
    subject_type: "invoice",
    subject_id: "in_b",
    details: { status: "held", diff: { delta_minutes: 20, delta_cents: 200 } },
    created_at: "2026-12-10T14:09:00+00:00",
  },
  {
    id: 7,
    // The real MCP shape (mcp-server/server.py, app/deals.py): an API principal whose actor is `agent:mcp`.
    actor: "agent:mcp",
    actor_kind: "api",
    action: "deal.blocked",
    subject_type: "deal",
    subject_id: "deal_1",
    details: { kind: "discount", params: { percent_off: 10, duration: "once" }, status: "blocked", allowed: false },
    created_at: "2026-12-10T14:06:00+00:00",
  },
  {
    id: 3,
    actor: "finance@aurva.example",
    actor_kind: "user",
    action: "policy.mode_changed",
    subject_type: "margin_policy",
    subject_id: "t_1",
    details: { from: "shadow", to: "enforce" },
    created_at: "2026-12-09T12:00:00+00:00",
  },
];

async function renderAudit() {
  render(
    <ToastProvider>
      <AuditPage />
    </ToastProvider>,
  );
  await flush();
}

describe("Invoices (Task 16): units and net-30", () => {
  const TOKENS = { unit: "tokens", per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" };
  const SENT_AT = 1799582400; // Jan 10, 2027 noon UTC
  const sentBluefin: Invoice = {
    ...heldBluefin,
    status: "sent",
    diff_json: null,
    card_last4: null,
    collection_method: "send_invoice",
    hosted_invoice_url: "https://invoice.stripe.com/i/test_in_b",
    due_date: SENT_AT,
  };

  it("a sent net-30 invoice shows Sent with its due date and a hosted invoice link", async () => {
    mockApi({ [INVOICES]: list(sentBluefin), [ME]: { body: FINANCE } });
    await renderInvoices();

    const row = openRow("Bluefin Health").closest("tr")!;
    expect(within(row).getByText("Sent")).toBeTruthy();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();
    expect(panel.textContent).toContain("Sent · due Jan 10");
    const link = within(panel).getByRole("link", { name: "Hosted invoice ↗" });
    expect(link.getAttribute("href")).toBe("https://invoice.stripe.com/i/test_in_b");
    expect(link.getAttribute("rel")).toContain("noopener");
  });

  it("a held tokens invoice explains the gap in tokens and the usage ledger", async () => {
    const more: Invoice = { ...heldBluefin, diff_json: { delta_minutes: 2000, delta_cents: 4 } };
    const fewer: Invoice = { ...heldBluefin, stripe_invoice_id: "in_f", customer: "Lantern Retail", diff_json: { delta_minutes: -500, delta_cents: -1 } };
    mockApi({ [INVOICES]: () => ({ body: { items: [more, fewer], held_count: 2, unit: TOKENS } }), [ME]: { body: FINANCE } });
    await renderInvoices();

    expect(screen.getByRole("columnheader", { name: /^Tokens \(Stripe/ })).toBeTruthy();
    fireEvent.click(openRow("Bluefin Health"));
    expect(
      within(drawer()).getByText("Stripe has 2,000 more tokens than your usage ledger. No usage record backs them."),
    ).toBeTruthy();
    expect(drawer().textContent).toContain("Correction: 2,000 unverified tokens removed");
    escape();
    fireEvent.click(openRow("Lantern Retail"));
    expect(
      within(screen.getByRole("dialog", { name: /Lantern Retail/ })).getByText(
        "Your usage ledger has 500 tokens Stripe didn't bill. They may still be on their way.",
      ),
    ).toBeTruthy();
  });

  it("tokens: banner, status help and no-usage text say usage ledger and tokens", async () => {
    const notChecked: Invoice = { ...heldBluefin, stripe_invoice_id: "in_nc", customer: "Lantern Retail", status: "not_checked", diff_json: null, stripe_quantity: null, ledger_quantity: null, stripe_amount_cents: null };
    mockApi({ [INVOICES]: () => ({ body: { items: [heldBluefin, notChecked], held_count: 1, unit: TOKENS } }), [ME]: { body: FINANCE } });
    await renderInvoices();
    expect(screen.getByText(/nothing is charged until it matches your usage ledger\./)).toBeTruthy();
    expect(screen.getByText("Comparing Stripe usage with the usage ledger.")).toBeTruthy();
    expect(screen.getByText("Tokens and amount match. MarginPulse finalizes and charges.")).toBeTruthy();
    expect(screen.getByText("Usage batches are still on their way to Stripe. Checks again in 30 s.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("call ledger");
    fireEvent.click(openRow("Lantern Retail"));
    expect(within(screen.getByRole("dialog", { name: /Lantern Retail/ })).getByText("This invoice has no usage line, so there is nothing to verify against the usage ledger.")).toBeTruthy();
    escape();
    fireEvent.click(openRow("Bluefin Health"));
    expect(within(drawer()).getByText("Nothing is charged until this invoice matches your usage ledger.")).toBeTruthy();
  });

  it("tokens: a waiting or undelivered invoice speaks of usage batches, not call batches", async () => {
    const waiting: Invoice = { ...heldBluefin, stripe_invoice_id: "in_w", status: "waiting", diff_json: { pending_batches: 3 } };
    const failed: Invoice = {
      ...heldBluefin, stripe_invoice_id: "in_x", customer: "Lantern Retail", diff_json: { reason: "usage delivery failed" },
    };
    mockApi({ [INVOICES]: () => ({ body: { items: [waiting, failed], held_count: 1, unit: TOKENS } }), [ME]: { body: FINANCE } });
    await renderInvoices();

    fireEvent.click(openRow("Bluefin Health"));
    expect(within(drawer()).getByText("3 usage batches are still on their way to Stripe. Checking again in 30s.")).toBeTruthy();
    escape();
    fireEvent.click(openRow("Lantern Retail"));
    const panel = screen.getByRole("dialog", { name: /Lantern Retail/ });
    expect(within(panel).getByText("A usage batch for this period couldn't be delivered to Stripe, so Stripe is missing usage.")).toBeTruthy();
    expect(within(panel).getByText("A usage batch failed to reach Stripe")).toBeTruthy();
    expect(document.body.textContent).not.toContain("call batch");
  });

  it("keeps the minutes copy when the list has no unit or says minutes", async () => {
    mockApi({ [INVOICES]: list(heldBluefin), [ME]: { body: FINANCE } });
    await renderInvoices();
    expect(screen.getByRole("columnheader", { name: /^Minutes \(Stripe/ })).toBeTruthy();
    expect(screen.getByText("Minutes and amount match. MarginPulse finalizes and charges.")).toBeTruthy();
    expect(screen.getByText("Comparing Stripe usage with the call ledger.")).toBeTruthy();
  });
});

describe("Invoices (Task 18): verified footer", () => {
  it("a paid invoice shows the footer it was written with", async () => {
    const paid: Invoice = { ...heldBluefin, status: "paid", diff_json: null, footer_text: "Usage reviewed and released by Acme via MarginPulse." };
    mockApi({ [INVOICES]: list(paid), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();
    expect(within(panel).getByRole("heading", { name: "Invoice footer" })).toBeTruthy();
    expect(within(panel).getByText("Written to the invoice")).toBeTruthy();
    expect(within(panel).getByText("Usage reviewed and released by Acme via MarginPulse.")).toBeTruthy();
    expect(within(panel).queryByText("Will be written when it charges")).toBeNull();
  });

  it("a held invoice shows the footer that will be written", async () => {
    const held: Invoice = { ...heldBluefin, footer_text: null, footer_preview: "Usage verified against the call ledger by Acme via MarginPulse." };
    mockApi({ [INVOICES]: list(held), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    const panel = drawer();
    expect(within(panel).getByText("Will be written when it charges")).toBeTruthy();
    expect(within(panel).getByText("Usage verified against the call ledger by Acme via MarginPulse.")).toBeTruthy();
    expect(within(panel).queryByText("Written to the invoice")).toBeNull();
  });

  it("shows no footer section when the API sends neither", async () => {
    mockApi({ [INVOICES]: list(heldBluefin), [ME]: { body: FINANCE } });
    await renderInvoices();
    fireEvent.click(openRow("Bluefin Health"));
    expect(within(drawer()).queryByRole("heading", { name: "Invoice footer" })).toBeNull();
  });
});

describe("Audit (S5)", () => {
  it("shows the chain verified with the record count, and a day-grouped timeline", async () => {
    mockApi({ [AUDIT]: { body: { items: events } }, [VERIFY]: { body: chain({}, {}) } });
    await renderAudit();

    expect(screen.getByRole("heading", { level: 1, name: "Audit trail" })).toBeTruthy();
    expect(screen.getByText("Chain verified · 31,642 records")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Today · Dec 10, 2026" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Dec 9, 2026" })).toBeTruthy();
    expect(screen.getByText("Held invoice in_b — minutes differ by +20")).toBeTruthy();
    expect(screen.getByText("AI agent requested a 10% discount (next invoice) — Blocked (R1)")).toBeTruthy();
    expect(screen.getByText("finance@ switched enforcement from Shadow to Enforce")).toBeTruthy();
  });

  it("I3: names the MCP agent (actor agent:mcp, kind api) as the AI agent with the robot icon", async () => {
    mockApi({ [AUDIT]: { body: { items: events } }, [VERIFY]: { body: chain({}, {}) } });
    await renderAudit();
    const row = screen.getByText("AI agent requested a 10% discount (next invoice) — Blocked (R1)").closest("li")!;
    expect(row.querySelector(".ev-ic")!.classList.contains("agent")).toBe(true);
    expect(row.querySelector(".ev-ic")!.classList.contains("api")).toBe(false);
    expect(row.querySelector(".ev-meta")!.textContent).toBe("AI agent (MCP) · agent:mcp · Decisions");
  });

  it("R-9: names the broken record and shows the reason", async () => {
    mockApi({
      [AUDIT]: { body: { items: events } },
      [VERIFY]: { body: chain({}, { ok: false, broken_at_id: 7, reason: "record 7 does not match the chain" }) },
    });
    await renderAudit();
    expect(screen.getByText("Chain broken at record #7")).toBeTruthy();
    expect(screen.getByText("Audit trail: record 7 does not match the chain")).toBeTruthy();
    expect(screen.getByText(/Record #7 doesn't match the chain/)).toBeTruthy();
  });

  it("R-9: a chain with missing records and no broken id says so", async () => {
    mockApi({
      [AUDIT]: { body: { items: events } },
      [VERIFY]: { body: chain({ ok: false, broken_at_id: null, reason: "chain has 31598 of 31600 recorded records" }, {}) },
    });
    await renderAudit();
    expect(screen.getByText("Chain broken: records missing")).toBeTruthy();
    expect(screen.getByText("Call ledger: chain has 31598 of 31600 recorded records")).toBeTruthy();
    expect(screen.queryByText(/Chain broken at record/)).toBeNull();
  });

  it("verifies again on demand and filters by kind", async () => {
    let report = chain({}, {});
    const api = mockApi({ [AUDIT]: { body: { items: events } }, [VERIFY]: () => ({ body: report }) });
    await renderAudit();
    expect(callsTo(api, VERIFY)).toHaveLength(1);

    report = chain({}, { ok: false, broken_at_id: 9, reason: "record 9 does not match the chain" });
    fireEvent.click(screen.getByRole("button", { name: "Verify now" }));
    await flush();
    expect(callsTo(api, VERIFY)).toHaveLength(2);
    expect(screen.getByText("Chain broken at record #9")).toBeTruthy();

    const chip = screen.getByRole("button", { name: "Invoices" });
    fireEvent.click(chip);
    await flush();
    expect(chip.getAttribute("aria-pressed")).toBe("true");
    expect(callsTo(api, AUDIT).some((c) => c.url.includes("kind=invoices"))).toBe(true);
  });

  it("expands an event into a definition list with a raw view", async () => {
    mockApi({ [AUDIT]: { body: { items: events } }, [VERIFY]: { body: chain({}, {}) } });
    await renderAudit();
    const toggle = screen.getAllByRole("button", { name: /^Details/ })[0];
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const details = document.getElementById(toggle.getAttribute("aria-controls")!)!;
    expect(within(details).getByText("#9")).toBeTruthy();
    fireEvent.click(within(details).getByRole("button", { name: "View raw" }));
    expect(details.querySelector("pre")!.textContent).toContain('"action": "invoice.held"');
  });

  it("searches the loaded events", async () => {
    mockApi({ [AUDIT]: { body: { items: events } }, [VERIFY]: { body: chain({}, {}) } });
    await renderAudit();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search events" }), { target: { value: "enforce" } });
    await advance(200);
    expect(screen.queryByText("Held invoice in_b — minutes differ by +20")).toBeNull();
    expect(screen.getByText("finance@ switched enforcement from Shadow to Enforce")).toBeTruthy();
  });
});

// --- Audit for a self-serve company (final fixes, item 6) -------------------------------------------------------

describe("Audit: self-serve actions", () => {
  const tokens = unitView("tokens");
  const ev = (action: string, details: Record<string, unknown> = {}, over: Partial<AuditEvent> = {}): AuditEvent => ({
    id: 1, actor: "owner@acme.example", actor_kind: "user", action, subject_type: "x", subject_id: "ec_contoso",
    details, created_at: "2026-12-10T14:09:00+00:00", ...over,
  });

  it("categorizes with the same prefixes as backend KIND_PREFIXES", () => {
    const source = readFileSync(resolve(__dirname, "../../../../../../backend/app/routers/audit.py"), "utf8");
    const block = /KIND_PREFIXES = \{([\s\S]*?)\n\}/.exec(source)![1];
    const label: Record<string, string> = { decisions: "Decisions", invoices: "Invoices", calls: "Calls", settings: "Settings" };
    let checked = 0;
    for (const [, kind, prefixes] of block.matchAll(/"(\w+)": \(([^)]*)\)/g)) {
      for (const [, prefix] of prefixes.matchAll(/"([a-z_]+\.)"/g)) {
        expect([prefix, categoryOf(`${prefix}anything`)]).toEqual([prefix, label[kind]]);
        checked += 1;
      }
    }
    expect(checked).toBeGreaterThanOrEqual(13);
    expect(categoryOf("usage.ingested", tokens)).toBe("Usage");
    expect(categoryOf("calls.ingested")).toBe("Calls");
    expect(categoryOf("something.else")).toBe("Other");
  });

  const described: [AuditEvent, string][] = [
    [ev("usage.ingested", { accepted: 1, duplicate: 0, rejected: 0 }, { actor: "api:3", actor_kind: "api" }), "API key 3 sent 1 usage event"],
    [ev("usage.ingested", { accepted: 40, duplicate: 2, rejected: 1 }, { actor: "api:3", actor_kind: "api" }), "API key 3 sent 40 usage events (2 duplicates, 1 rejected)"],
    [ev("plan.created", { plan_key: "growth", version: 1 }), "owner@ created the Growth plan"],
    [ev("plan.updated", { plan_key: "growth", version: 2 }), "owner@ updated the Growth plan (version 2)"],
    [ev("tenant.registered", { company_name: "Acme Legal", email: "owner@acme.example" }), "owner@ created the Acme Legal workspace"],
    [ev("team.member_added", { email: "sales@acme.example", role: "deal_desk" }), "owner@ added sales@acme.example to the team as Deal desk"],
    [ev("stripe.connected", { account_id: "acct_1", account_name: "Acme Legal" }), "owner@ connected Stripe (Acme Legal)"],
    [ev("stripe.connected", { account_id: "acct_1", account_name: null }), "owner@ connected Stripe (acct_1)"],
    [ev("stripe.disconnected"), "owner@ disconnected Stripe"],
    [ev("customer.added", { external_ref: "contoso", plan_key: "growth" }), "owner@ added customer contoso on the Growth plan"],
    [ev("customer.portal_link_created"), "owner@ created a Stripe customer portal link for ec_contoso"],
    [ev("usage.alert_set", { threshold_units: 50_000 }), "owner@ set a usage alert at 50,000 tokens for ec_contoso"],
    [ev("usage.alert_removed"), "owner@ removed the usage alert for ec_contoso"],
    [ev("usage.alert_triggered", { threshold_units: 50_000, value: 52_000 }, { actor: "stripe", actor_kind: "system" }), "Usage alert for ec_contoso: crossed 50,000 tokens"],
    [ev("usage.cancelled_at_source", { identifier: "mp-inject-1", units: 20 }), "owner@ cancelled 20 tokens at Stripe (mp-inject-1)"],
    [ev("stripe.event_skipped", { event_id: "evt_1", type: "invoice.created", attempts: 5 }, { actor: "event_pull", actor_kind: "system" }), "MarginPulse skipped Stripe event invoice.created after 5 attempts"],
    [ev("invoice.sent", { status: "sent", due_date: 1799582400 }, { subject_id: "in_b", actor: "system", actor_kind: "system" }), "Sent invoice in_b to the customer, due Jan 10, 2027"],
    [ev("invoice.footer_failed", { error: "x" }, { subject_id: "in_b", actor: "system", actor_kind: "system" }), "Stripe didn't take the verification footer on invoice in_b"],
    [ev("deal.quote_created", { stripe_quote_id: "qt_1" }, { actor: "sales@acme.example" }), "sales@ created a Stripe quote (qt_1)"],
  ];
  it.each(described.map(([event, text]) => ({ event, text })))("describes: $text", ({ event, text }) => {
    expect(describeEvent(event, tokens)).toBe(text);
  });

  it("invoice entries for tokens say tokens and the usage ledger; Aurva keeps minutes and the call ledger", () => {
    const held = ev("invoice.held", { diff: { delta_minutes: 2000, delta_cents: 4 } }, { subject_id: "in_b" });
    const verified = ev("invoice.verified", {}, { subject_id: "in_b" });
    const verifying = ev("invoice.verifying", {}, { subject_id: "in_b" });
    const waiting = ev("invoice.waiting", { diff: { pending_batches: 2 } }, { subject_id: "in_b" });
    const shadow = ev("invoice.shadow_mismatch", { diff: { delta_minutes: -5 } }, { subject_id: "in_b" });
    expect(describeEvent(held, tokens)).toBe("Held invoice in_b — tokens differ by +2,000");
    expect(describeEvent(verified, tokens)).toBe("Verified invoice in_b — tokens and amount match the usage ledger");
    expect(describeEvent(verifying, tokens)).toBe("Verifying invoice in_b against the usage ledger");
    expect(describeEvent(waiting, tokens)).toBe("Invoice in_b is waiting for usage (2 usage batches on the way)");
    expect(describeEvent(shadow, tokens)).toBe("Shadow check for invoice in_b: mismatch (−5 tokens) — charged anyway");

    expect(describeEvent({ ...held, details: { diff: { delta_minutes: 20 } } })).toBe("Held invoice in_b — minutes differ by +20");
    expect(describeEvent(verified)).toBe("Verified invoice in_b — minutes and amount match the call ledger");
    expect(describeEvent(waiting)).toBe("Invoice in_b is waiting for usage (2 call batches on the way)");
    expect(describeEvent(shadow)).toBe("Shadow check for invoice in_b: mismatch (−5 min) — charged anyway");
  });

  it("a self-serve token company's Audit reads its unit from /plans: tokens, Usage filter and usage ledger", async () => {
    const tenant = {
      id: "acme", name: "Acme Legal", source: "self_serve", usage_unit: null, unit_label: null, per: 1, price_suffix: "/min",
      singular: "minute", plural: "minutes", stripe_connected: true, stripe_account_id: null,
      features: { cancel_at_source: false, usage_alerts: false, quotes: false },
    };
    const usage = ev("usage.ingested", { accepted: 1, duplicate: 0, rejected: 0 }, { id: 10, actor: "api:3", actor_kind: "api" });
    mockApi({
      [ME]: { body: { ...FINANCE, tenant } },
      "GET /api/v1/plans": { body: { unit: "tokens", unit_label: null, per: 1000, price_suffix: "/1K tokens", plans: [] } },
      [AUDIT]: { body: { items: [usage, events[0]] } },
      [VERIFY]: { body: chain({ ok: false, broken_at_id: null, reason: "records missing" }, {}) },
    });
    await renderAudit();
    await flush();
    await flush();

    expect(screen.getByText("Held invoice in_b — tokens differ by +20")).toBeTruthy();
    expect(screen.getByText("API key 3 sent 1 usage event").closest("li")!.querySelector(".ev-meta")!.textContent).toContain("· Usage");
    expect(screen.getByRole("button", { name: "Usage" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Calls" })).toBeNull();
    expect(screen.getByText("Usage ledger: records missing")).toBeTruthy();
  });
});
