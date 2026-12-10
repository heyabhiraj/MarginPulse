import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard" }));

import { AppShell } from "../AppShell";
import { setPresenting } from "../../lib/present";
import type { Me } from "../../lib/types";

type Route = { status?: number; body: unknown };

function mockApi(routes: Record<string, Route>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).replace(/\?.*$/, "");
    const route = routes[path] ?? { status: 404, body: { detail: "Not Found" } };
    const status = route.status ?? 200;
    return { ok: status < 400, status, headers: new Headers(), json: async () => route.body };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const margin = {
  customers: [],
  totals: { minutes: 0, revenue_cents: 0, cost_micros: 0, margin_bps: null, below_floor_count: 0 },
  policy: { floor_bps: 2500, enforcement_mode: "enforce" },
  period: { start: 1797033600, end: 1799712000 },
  latest_calls: [],
};
const base = { "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: { items: [], held_count: 0 } } };
const progress = { running: false, calls_done: 0, calls_total: 0, error: null };

const FINANCE: Me = { email: "finance@aurva.example", customer_id: "aurva", role: "finance_admin" };
const SALES: Me = { email: "sales@aurva.example", customer_id: "aurva", role: "deal_desk" };

const presenting = () => document.documentElement.hasAttribute("data-present");

function renderShell(user: Me = FINANCE) {
  return render(
    <AppShell user={user} onSignOut={() => undefined}>
      <label>
        Search
        <input type="text" />
      </label>
    </AppShell>,
  );
}

beforeEach(() => {
  window.sessionStorage.clear();
  setPresenting(false);
  window.history.replaceState(null, "", "/dashboard");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  setPresenting(false);
  window.sessionStorage.clear();
});

describe("presenting mode (UX spec §11)", () => {
  it("turns on with ?present=1 and is remembered for the session", async () => {
    window.history.replaceState(null, "", "/dashboard?present=1");
    mockApi(base);
    renderShell();

    await waitFor(() => expect(presenting()).toBe(true));
    expect(window.sessionStorage.getItem("mp-present")).toBe("1");
  });

  it("comes back from sessionStorage after a reload", async () => {
    window.sessionStorage.setItem("mp-present", "1");
    mockApi(base);
    renderShell();

    await waitFor(() => expect(presenting()).toBe(true));
  });

  it("toggles with the P key, but not while typing or with a modifier", async () => {
    mockApi(base);
    renderShell();
    await screen.findByText("Enforcing");
    expect(presenting()).toBe(false);

    fireEvent.keyDown(document.body, { key: "p" });
    expect(presenting()).toBe(true);
    expect(window.sessionStorage.getItem("mp-present")).toBe("1");
    fireEvent.keyDown(document.body, { key: "P", shiftKey: true });
    expect(presenting()).toBe(false);
    expect(window.sessionStorage.getItem("mp-present")).toBe("0");

    const input = screen.getByLabelText("Search");
    input.focus();
    fireEvent.keyDown(input, { key: "p" });
    expect(presenting()).toBe(false);

    fireEvent.keyDown(document.body, { key: "p", metaKey: true });
    fireEvent.keyDown(document.body, { key: "p", ctrlKey: true });
    expect(presenting()).toBe(false);
  });

  it("keeps working when sessionStorage is unavailable", async () => {
    const getItem = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    mockApi(base);
    renderShell();
    await screen.findByText("Enforcing");

    fireEvent.keyDown(document.body, { key: "p" });
    expect(presenting()).toBe(true);
    getItem.mockRestore();
    setItem.mockRestore();
  });
});

describe("Demo console access (R-41)", () => {
  it("never appears for a deal-desk user, even when the console answers", async () => {
    const api = mockApi({ ...base, "/api/v1/demo/progress": { body: progress } });
    renderShell(SALES);
    await screen.findByText("Enforcing");

    expect(screen.queryByRole("button", { name: "Demo console" })).toBeNull();
    expect(api.mock.calls.some(([input]) => String(input).includes("/demo/"))).toBe(false);
  });

  it("stays hidden for a finance admin when the backend refuses it (403)", async () => {
    mockApi({ ...base, "/api/v1/demo/progress": { status: 403, body: { error: { code: "forbidden", message: "Finance admins only" } } } });
    renderShell(FINANCE);
    await screen.findByText("Enforcing");

    expect(screen.queryByRole("button", { name: "Demo console" })).toBeNull();
  });

  it("opens the five-step console for a finance admin", async () => {
    mockApi({ ...base, "/api/v1/demo/progress": { body: progress } });
    renderShell(FINANCE);

    const open = await screen.findByRole("button", { name: "Demo console" });
    fireEvent.click(open);
    const panel = document.getElementById("demo")!;
    expect(panel.hasAttribute("inert")).toBe(false);
    for (const title of [
      "1. Stream a month of calls",
      "2. Check Stripe has every minute",
      "3. Inject 20 duplicate minutes",
      "4. Advance clock to period end",
      "5. New customer via Checkout",
    ]) {
      expect(screen.getByRole("heading", { name: title })).toBeTruthy();
    }
  });
});
