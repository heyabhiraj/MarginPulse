import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CostsScreen } from "../costs/CostsScreen";

const api = vi.hoisted(() => ({
  getRates: vi.fn(),
  putRate: vi.fn(),
  deleteRate: vi.fn(),
  getProviders: vi.fn(),
  connectProvider: vi.fn(),
  disconnectProvider: vi.fn(),
  getProviderDrift: vi.fn(),
}));
vi.mock("../../../lib/api", () => api);
vi.mock("../../../lib/useCurrentUser", () => ({ useCurrentUser: () => ({ role: "finance_admin" }), isFinanceAdmin: () => true }));

afterEach(() => {
  cleanup();
  Object.values(api).forEach((f) => f.mockReset());
});

describe("CostsScreen", () => {
  it("lists rates and saves a new one", async () => {
    api.getRates.mockResolvedValue({ rates: [{ provider: "openai", model: "gpt-x", input_per_million_usd: "2.5", output_per_million_usd: "10", cached_input_per_million_usd: null }] });
    api.getProviders.mockResolvedValue({ providers: [{ provider: "openai", connected: false }, { provider: "anthropic", connected: false }] });
    api.putRate.mockResolvedValue({});
    render(<CostsScreen />);
    expect(await screen.findByText("gpt-x")).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("the model name you call"), { target: { value: "claude-y" } });
    fireEvent.change(screen.getByPlaceholderText("2.50"), { target: { value: "3" } });
    fireEvent.change(screen.getByPlaceholderText("10"), { target: { value: "15" } });
    fireEvent.click(screen.getByRole("button", { name: "Save rate" }));
    await waitFor(() =>
      expect(api.putRate).toHaveBeenCalledWith({ provider: "openai", model: "claude-y", input_per_million_usd: "3", output_per_million_usd: "15" }),
    );
  });

  it("shows the gap for a connected provider", async () => {
    api.getRates.mockResolvedValue({ rates: [] });
    api.getProviders.mockResolvedValue({ providers: [{ provider: "openai", connected: true }, { provider: "anthropic", connected: false }] });
    api.getProviderDrift.mockResolvedValue({
      providers: [{ provider: "openai", days: 30, reported_micros: 10_000_000, reported_calls: 4, provider_micros: 12_500_000, drift_micros: 2_500_000, drift_pct: 20, error: null }],
    });
    render(<CostsScreen />);
    expect(await screen.findByText("20%")).toBeTruthy();
    expect(screen.getByText(/Reported \$10\.00 \(4 calls\)/)).toBeTruthy();
  });

  it("shows a provider's refusal", async () => {
    api.getRates.mockResolvedValue({ rates: [] });
    api.getProviders.mockResolvedValue({ providers: [{ provider: "openai", connected: false }, { provider: "anthropic", connected: false }] });
    api.connectProvider.mockRejectedValue(new Error("The provider rejected this key. It must be an admin key."));
    render(<CostsScreen />);
    fireEvent.change(await screen.findByLabelText("OpenAI admin key"), { target: { value: "sk-admin-123456" } });
    fireEvent.click(screen.getAllByRole("button", { name: "Connect" })[0]);
    expect((await screen.findByRole("alert")).textContent).toContain("rejected this key");
  });
});
