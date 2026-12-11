import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import QuickCheckPage from "../page";

function response(data: unknown, ok = true) {
  return { ok, json: async () => data };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("quick check (CSV) integration settings", () => {
  it("creates an API key and displays its secret once", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/auth/api-keys") && init?.method === "POST") {
        return response({ id: 8, name: "CI", api_key: "mp_live_one-time-secret", created_at: new Date().toISOString() });
      }
      if (url.endsWith("/auth/api-keys")) return response({ items: [] });
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<QuickCheckPage />);

    expect(screen.getByRole("heading", { name: "Quick margin check from a CSV" })).toBeTruthy();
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
