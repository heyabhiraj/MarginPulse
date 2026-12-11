import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const nav = vi.hoisted(() => ({ pathname: "/dashboard/invoices" }));
vi.mock("next/navigation", () => ({ usePathname: () => nav.pathname }));

import { useState } from "react";

import { AppShell } from "../AppShell";
import { Drawer } from "../Drawer";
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
  nav.pathname = "/dashboard/invoices";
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
      "Margin Pulse", "Deal Desk", "Invoices", "Audit", "Setup", "Plans", "Quick check (CSV)",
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
    // R-41: the console is for finance admins only.
    render(<AppShell user={{ ...user, role: "finance_admin" }} onSignOut={() => undefined}><p>x</p></AppShell>);
    expect(await screen.findByRole("button", { name: "Demo console" })).toBeTruthy();
  });

  it("never offers the Demo console to a self-serve company, even a finance admin", async () => {
    const api = mockApi({
      "/api/v1/margin/customers": { body: margin },
      "/api/v1/invoices": { body: invoices },
      "/api/v1/demo/progress": { body: { running: false, calls_done: 0, calls_total: 0 } },
    });
    const tenant = {
      id: "acme", name: "Acme", source: "self_serve" as const, usage_unit: "tokens" as const, unit_label: null, per: 1000,
      price_suffix: "/1K tokens", singular: "token", plural: "tokens", stripe_connected: true, stripe_account_id: null,
      features: { cancel_at_source: false, usage_alerts: false, quotes: false },
    };
    render(<AppShell user={{ ...user, role: "finance_admin", tenant }} onSignOut={() => undefined}><p>x</p></AppShell>);
    await screen.findByText("Enforcing");
    expect(screen.queryByRole("button", { name: "Demo console" })).toBeNull();
    expect(api.mock.calls.some(([url]) => String(url).includes("/demo/"))).toBe(false);
  });

  it("M5: leaves the live indicator to Margin Pulse's own hero there, and shows it on other pages", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    nav.pathname = "/dashboard";
    const { unmount } = render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);
    await screen.findByText("Enforcing");
    expect(document.querySelector(".topbar .live")).toBeNull();
    unmount();

    nav.pathname = "/dashboard/invoices";
    render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);
    await screen.findByText("Enforcing");
    expect(document.querySelector(".topbar .live")).toBeTruthy();
  });

  it("M6: back from Stripe Checkout, says the customer is onboarded and drops ?checkout from the URL", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    nav.pathname = "/dashboard";
    window.history.replaceState(null, "", "/dashboard?checkout=success&x=1#top");
    render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);

    const toasts = document.querySelector(".toasts") as HTMLElement;
    await waitFor(() => expect(toasts.textContent).toContain("Customer onboarded"));
    expect(toasts.textContent).toContain("They'll appear on Margin Pulse once Stripe confirms.");
    expect(`${window.location.pathname}${window.location.search}${window.location.hash}`).toBe("/dashboard?x=1#top");
  });

  it("M6: a cancelled Checkout says so once and drops the param", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    nav.pathname = "/dashboard/setup";
    window.history.replaceState(null, "", "/dashboard/setup?checkout=cancelled");
    render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);

    const toasts = document.querySelector(".toasts") as HTMLElement;
    await waitFor(() => expect(toasts.textContent).toContain("Checkout cancelled"));
    expect(toasts.querySelectorAll(".toast")).toHaveLength(1);
    expect(`${window.location.pathname}${window.location.search}`).toBe("/dashboard/setup");
  });

  it("M6: shows no Checkout toast without the param", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);
    await screen.findByText("Enforcing");
    expect(document.querySelector(".toasts")!.textContent).toBe("");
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

describe("sign-in focus (Task 17)", () => {
  it("returns focus to the email field after a failed sign-in", async () => {
    mockApi({
      "/api/v1/auth/me": { status: 401, body: { error: { code: "request_error", message: "Dashboard session is no longer valid" } } },
      "/api/v1/auth/login": { status: 401, body: { error: { code: "request_error", message: "Invalid email or password" } } },
    });
    const u = userEvent.setup();
    render(<DashboardLayout><p>protected page</p></DashboardLayout>);
    await screen.findByRole("heading", { name: "Welcome back" });

    const email = screen.getByLabelText("Work email");
    await u.type(email, "finance@aurva.example");
    await u.type(screen.getByLabelText("Password"), "wrong-password");
    await u.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("That email and password don't match."));
    expect(document.activeElement).toBe(email);
    expect((email as HTMLInputElement).value).toBe("finance@aurva.example");
  });
});

/** jsdom has no matchMedia; answer `(max-width: Npx)` queries for a viewport `width` px wide. */
function mockViewport(width: number) {
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => {
      const max = /max-width:\s*(\d+)px/.exec(query);
      return {
        matches: max ? width <= Number(max[1]) : false,
        media: query,
        onchange: null,
        addEventListener() {},
        removeEventListener() {},
        addListener() {},
        removeListener() {},
        dispatchEvent: () => false,
      };
    },
  });
}

function DrawerHarness() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>Open details</button>
      <Drawer open={open} onClose={() => setOpen(false)} title="Details">
        <p>drawer body</p>
      </Drawer>
    </>
  );
}

describe("off-canvas nav below 1024px (R-43)", () => {
  afterEach(() => {
    delete (window as { matchMedia?: unknown }).matchMedia;
  });

  const sidebar = () => document.getElementById("sidebar")!;
  const mainWrap = () => document.querySelector(".main-wrap")!;

  it("makes the closed nav inert and the page inert while the nav is open", async () => {
    mockViewport(800);
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    const u = userEvent.setup();
    render(<AppShell user={user} onSignOut={() => undefined}><p>content</p></AppShell>);
    await screen.findByText("Enforcing");

    expect(sidebar().hasAttribute("inert")).toBe(true);
    expect(mainWrap().hasAttribute("inert")).toBe(false);

    const menu = screen.getByRole("button", { name: "Open navigation" });
    await u.click(menu);
    expect(menu.getAttribute("aria-expanded")).toBe("true");
    expect(sidebar().hasAttribute("inert")).toBe(false);
    expect(mainWrap().hasAttribute("inert")).toBe(true);
    await waitFor(() => expect(sidebar().contains(document.activeElement)).toBe(true));

    await u.keyboard("{Escape}");
    expect(menu.getAttribute("aria-expanded")).toBe("false");
    expect(sidebar().hasAttribute("inert")).toBe(true);
    expect(mainWrap().hasAttribute("inert")).toBe(false);
    await waitFor(() => expect(document.activeElement).toBe(menu));
  });

  it("never makes the sidebar inert at desktop widths", async () => {
    mockViewport(1440);
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    render(<AppShell user={user} onSignOut={() => undefined}><p>content</p></AppShell>);
    await screen.findByText("Enforcing");

    expect(sidebar().hasAttribute("inert")).toBe(false);
    expect(mainWrap().hasAttribute("inert")).toBe(false);
  });

  it("closes only the drawer when Escape is pressed inside it", async () => {
    mockViewport(800);
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    const u = userEvent.setup();
    render(<AppShell user={user} onSignOut={() => undefined}><DrawerHarness /></AppShell>);
    await screen.findByText("Enforcing");

    await u.click(screen.getByRole("button", { name: "Open details" }));
    const dialog = await screen.findByRole("dialog", { name: "Details" });
    const menu = screen.getByRole("button", { name: "Open navigation" });
    act(() => {
      fireEvent.click(menu);
    });
    expect(menu.getAttribute("aria-expanded")).toBe("true");

    within(dialog).getByRole("button", { name: "Close" }).focus();
    await u.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Details" })).toBeNull();
    expect(menu.getAttribute("aria-expanded")).toBe("true");
  });
});

describe("demo console steps aside below 1280px (I2)", () => {
  afterEach(() => {
    delete (window as { matchMedia?: unknown }).matchMedia;
  });

  const admin = { ...user, role: "finance_admin" as const };
  const demo = () => document.getElementById("demo")!;
  const DONE = { running: false, calls_done: 31_600, calls_total: 31_600, error: null };
  const syncRow = (name: string, ref: string, minutes: number) => ({
    external_ref: ref,
    name,
    ledger_minutes: minutes,
    stripe_minutes: minutes,
    pending_minutes: 0,
    injected_minutes: 0,
    ok: true,
  });
  const routes = {
    "/api/v1/margin/customers": { body: margin },
    "/api/v1/invoices": { body: invoices },
    "/api/v1/demo/progress": { body: DONE },
    "/api/v1/demo/stripe-sync": { body: { customers: [syncRow("Bluefin Health", "cc_bluefin", 40_120)] } },
    "/api/v1/demo/advance-clock": { body: { advanced_to: 1799582400 } },
  };
  const shell = () => (
    <AppShell user={admin} onSignOut={() => undefined}>
      <p>content</p>
    </AppShell>
  );

  async function openConsole() {
    const button = await screen.findByRole("button", { name: "Demo console" });
    fireEvent.click(button);
    expect(button.getAttribute("aria-expanded")).toBe("true");
    expect(demo().hasAttribute("inert")).toBe(false);
    return button;
  }

  it("closes the console when the route changes at the presenting viewport (1024px), where it covers the page", async () => {
    mockViewport(1024);
    mockApi(routes);
    const { rerender } = render(shell());
    const button = await openConsole();

    nav.pathname = "/dashboard/deals";
    rerender(shell());
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(demo().hasAttribute("inert")).toBe(true);
    expect(document.querySelector(".shell")!.classList.contains("demo-open")).toBe(false);
  });

  it("keeps the console open across routes at 1280px and wider, where the page makes room for it", async () => {
    mockViewport(1280);
    mockApi(routes);
    const { rerender } = render(shell());
    const button = await openConsole();

    nav.pathname = "/dashboard/deals";
    rerender(shell());
    expect(button.getAttribute("aria-expanded")).toBe("true");
    expect(demo().hasAttribute("inert")).toBe(false);
  });

  it("closes the console from Open Invoices, even when Invoices is already the page", async () => {
    mockViewport(1440);
    mockApi(routes);
    render(shell());
    const button = await openConsole();

    fireEvent.click(within(demo()).getByRole("button", { name: /Check Stripe has every minute/ }));
    const advance = within(demo()).getByRole("button", { name: /Advance clock to period end/ });
    await waitFor(() => expect(advance.getAttribute("aria-disabled")).toBeNull());
    fireEvent.click(advance);
    const open = await within(demo()).findByRole("link", { name: "Open Invoices" });
    open.focus();
    fireEvent.click(open);

    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(demo().hasAttribute("inert")).toBe(true);
    expect(document.activeElement).toBe(button);
  });
});

describe("AppShell mode tip (final fixes)", () => {
  const selfServe = {
    email: "owner@acme.example", customer_id: "acme", role: "deal_desk" as const,
    tenant: {
      id: "acme", name: "Acme Legal", source: "self_serve" as const, usage_unit: "tokens" as const, unit_label: null, per: 1000,
      price_suffix: "/1K tokens", singular: "token", plural: "tokens", stripe_connected: true, stripe_account_id: null,
      features: { cancel_at_source: false, usage_alerts: false, quotes: false },
    },
  };

  it("a self-serve company's Enforcing chip speaks of the usage ledger; Aurva's of the call ledger", async () => {
    mockApi({ "/api/v1/margin/customers": { body: margin }, "/api/v1/invoices": { body: invoices } });
    const { unmount } = render(<AppShell user={selfServe} onSignOut={() => undefined}><p>x</p></AppShell>);
    const chip = (await screen.findByText("Enforcing")).closest("a")!;
    expect(chip.getAttribute("data-tip")).toBe("Enforcing: blocks discounts below the floor and holds invoices that don't match the usage ledger.");
    unmount();

    render(<AppShell user={user} onSignOut={() => undefined}><p>x</p></AppShell>);
    const aurva = (await screen.findByText("Enforcing")).closest("a")!;
    expect(aurva.getAttribute("data-tip")).toBe("Enforcing: blocks discounts below the floor and holds invoices that don't match the call ledger.");
  });
});
