import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { mockApi, sequence } from "../../app/dashboard/__tests__/fixtures";
import { TOUR_KEY, Walkthrough } from "../Walkthrough";

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard", useRouter: () => ({ push: vi.fn() }) }));

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("first-time walkthrough", () => {
  it("starts on Load sample data, runs the simulation to the end and moves on to the margin step", async () => {
    const fetchMock = mockApi({
      "/api/v1/demo/simulate": { body: { running: true, calls_done: 0, calls_total: 30, error: null } },
      "/api/v1/demo/progress": sequence([
        { running: true, calls_done: 10, calls_total: 30, error: null },
        { running: false, calls_done: 30, calls_total: 30, error: null },
      ]),
    });
    const u = userEvent.setup();
    render(<Walkthrough onClose={() => undefined} onOpenDemo={() => undefined} />);

    expect(screen.getByText("1. Load sample data")).toBeTruthy();
    await u.click(screen.getByRole("button", { name: /load sample data/i }));

    expect(await screen.findByText("2. See who is losing money", {}, { timeout: 6000 })).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/demo/simulate"))).toBe(true);
  });

  it("shows the error when the simulation fails", async () => {
    mockApi({ "/api/v1/demo/simulate": { status: 500, body: { error: { code: "x", message: "Stripe is unreachable" } } } });
    const u = userEvent.setup();
    render(<Walkthrough onClose={() => undefined} onOpenDemo={() => undefined} />);

    await u.click(screen.getByRole("button", { name: /load sample data/i }));
    expect((await screen.findByRole("alert")).textContent).toContain("Stripe");
  });

  it("walks through the four steps and remembers that it was finished", async () => {
    mockApi({});
    const onClose = vi.fn();
    const onOpenDemo = vi.fn();
    const u = userEvent.setup();
    render(<Walkthrough onClose={onClose} onOpenDemo={onOpenDemo} />);

    await u.click(screen.getByRole("button", { name: "Skip" }));
    expect(screen.getByText("2. See who is losing money")).toBeTruthy();
    await u.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByRole("link", { name: "Open Deal Desk" }).getAttribute("href")).toBe("/dashboard/deals");
    await u.click(screen.getByRole("button", { name: "Next" }));
    await u.click(screen.getByRole("button", { name: "Open Demo console" }));
    expect(onOpenDemo).toHaveBeenCalled();

    await act(async () => undefined);
    await u.click(screen.getByRole("button", { name: "Finish" }));
    expect(onClose).toHaveBeenCalled();
    await waitFor(() => expect(window.localStorage.getItem(TOUR_KEY)).toBe("done"));
  });
});
