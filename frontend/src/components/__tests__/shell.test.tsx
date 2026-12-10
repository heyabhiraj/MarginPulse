import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard/invoices" }));

import { AppShell } from "../AppShell";
import DashboardLayout from "../../app/dashboard/layout";

type Route = { status?: number; body: unknown };

function mockApi(routes: Record<string, Route | ((init?: RequestInit) => Route)>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace(/\?.*$/, "");
    const entry = routes[path];
    const route = typeof entry === "function" ? entry(init) : entry ?? { status: 404, body: { detail: "Not Found" } };
    const status = route.status ?? 200;
    return { ok: status < 400, status, headers: new Headers(), json: async () => route.body };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const margin = {
  customers: [],
  totals: { minutes: 118180, revenue_cents: 1381800, cost_micros: 8708000000, margin_bps: 3700, below_floor_count: 1 },
  policy: { floor_bps: 2500, enforcement_mode: "enforce" },
  period: { start: 1797033600, end: 1799712000 },
  latest_calls: [],
};
const invoices = { items: [], held_count: 1 };
const user = { email: "finance@aurva.example", customer_id: "aurva" };

beforeEach(() => {
  window.history.replaceState(null, "", "/dashboard/invoices");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AppShell", () => {
  it("lists the sections in demo order with held and below-floor badges", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    render(<AppShell user={user} onSignOut={() => undefined}><p>content</p></AppShell>);

    const nav = screen.getByRole("navigation", { name: "Main" });
    const names = within(nav).getAllByRole("link").map((a) => a.querySelector(".nav-text")?.textContent);
    expect(names).toEqual([
      "Margin Pulse", "Deal Desk", "Invoices", "Audit", "Setup", "Quick check (CSV)",
    ]);
    expect(within(nav).getByRole("link", { name: /Invoices/ }).getAttribute("aria-current")).toBe("page");
    expect(await within(nav).findByRole("link", { name: /Margin Pulse.*1 below floor/ })).toBeTruthy();
    expect(await within(nav).findByRole("link", { name: /Invoices.*1 held/ })).toBeTruthy();
    expect(await screen.findByText("Enforcing")).toBeTruthy();
    expect(screen.getByText("content")).toBeTruthy();
  });

  it("shows the Demo button only when the demo console answers", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    const { unmount } = render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);
    await screen.findByText("Enforcing");
    expect(screen.queryByRole("button", { name: "Demo console" })).toBeNull();
    unmount();

    mockApi({
      "/api/v1/margin/customers": { body: margin },
      "/api/v1/invoices": { body: invoices },
      "/api/v1/demo/progress": { body: { running: false, calls_done: 0, calls_total: 0 } },
    });
    render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);
    expect(await screen.findByRole("button", { name: "Demo console" })).toBeTruthy();
  });

  it("shows a role chip only when the identity carries a role", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    const { unmount } = render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);
    await screen.findByText("Enforcing");
    expect(screen.queryByText("Finance admin")).toBeNull();
    unmount();

    render(<AppShell user={{ ...user, role: "deal_desk" }} onSignOut={() => undefined}><p>x</p></AppShell>);
    expect((await screen.findAllByText("Deal desk")).length).toBeGreaterThan(0);
  });
});

describe("dashboard layout", () => {
  it("shows sign-in when there is no session, then the shell after signing in", async () => {
    let signedIn = false;
    mockApi({
      "/api/v1/auth/me": () => (signedIn ? { body: user } : { status: 401, body: { error: { code: "request_error", message: "Dashboard session is no longer valid" } } }),
      "/api/v1/auth/login": (init) => {
        const { password } = JSON.parse(String(init?.body));
        if (password !== "right-password") return { status: 401, body: { error: { code: "request_error", message: "Invalid email or password" } } };
        signedIn = true;
        return { body: { user } };
      },
      "/api/v1/margin/customers": { body: margin },
      "/api/v1/invoices": { body: invoices },
    });
    const u = userEvent.setup();
    render(<DashboardLayout><p>protected page</p></DashboardLayout>);

    expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeTruthy();
    expect(screen.queryByText("protected page")).toBeNull();

    await u.type(screen.getByLabelText("Work email"), "finance@aurva.example");
    await u.type(screen.getByLabelText("Password"), "wrong-password");
    await u.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("That email and password don't match."));

    await u.clear(screen.getByLabelText("Password"));
    await u.type(screen.getByLabelText("Password"), "right-password");
    await u.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByText("protected page")).toBeTruthy();
    await waitFor(() => expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy());
  });
});
