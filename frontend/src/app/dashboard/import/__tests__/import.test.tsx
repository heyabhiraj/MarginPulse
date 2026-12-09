import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import Dashboard from "../page";

function response(data: unknown, ok = true) {
  return { ok, json: async () => data };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("dashboard integration settings", () => {
  it("creates an API key after dashboard login and displays its secret once", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/auth/me")) return response({}, false);
      if (url.endsWith("/auth/login")) return response({ user: { email: "owner@example.com", customer_id: "tenant-a" } });
      if (url.endsWith("/usage")) return response({ items: [] });
      if (url.endsWith("/billing")) return response({
        usage_total: 0,
        stripe_configured: false,
        subscription: { status: "not_started", payment_status: "unknown", current_period_end: null },
        subscription_events: [],
        invoices: [],
      });
      if (url.endsWith("/auth/api-keys") && init?.method === "POST") {
        return response({ id: 8, name: "CI", api_key: "mp_live_one-time-secret", created_at: new Date().toISOString() });
      }
      if (url.endsWith("/auth/api-keys")) return response({ items: [] });
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<Dashboard />);

    await screen.findByRole("heading", { name: "Welcome back" });
    await user.type(screen.getByLabelText("Password"), "mp_demo_password_change_me");
    await user.click(screen.getByRole("button", { name: /sign in/i }));
    await user.click(await screen.findByRole("button", { name: /integrations/i }));
    await screen.findByRole("heading", { name: "API keys & integrations" });
    await user.type(screen.getByLabelText("Create an API key"), "CI");
    await user.click(screen.getByRole("button", { name: "Create key" }));

    expect(await screen.findByText("mp_live_one-time-secret")).toBeTruthy();
    expect(screen.getByText(/shown only once/i)).toBeTruthy();
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/auth/api-keys",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });
});
