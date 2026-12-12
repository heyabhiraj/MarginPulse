import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { CostSpreadCard } from "../_pulse/spread";
import { bluefin, lantern } from "./fixtures";

afterEach(cleanup);

describe("Why costs differ card", () => {
  it("names the cheapest and costliest customer, the gap and the main driver", () => {
    const dear = { ...bluefin, status: "below_floor" as const, cost_mix_micros_per_min: { stt: 15_000, llm: 80_000, tts: 20_000, telephony: 10_000 } };
    const cheap = { ...lantern, cost_mix_micros_per_min: { stt: 10_000, llm: 12_000, tts: 13_000, telephony: 10_000 } };
    render(<CostSpreadCard customers={[dear, cheap]} />);

    expect(screen.getByRole("heading", { name: "Why costs differ between customers" })).toBeTruthy();
    expect(screen.getByText("2.8× apart")).toBeTruthy();
    expect(screen.getByText(/Most of the gap is/).textContent).toContain("LLM");
    expect(screen.getByText(/is below your margin floor/)).toBeTruthy();
    expect(screen.getByText("Four ways to price around it")).toBeTruthy();
  });

  it("stays hidden with one customer or no real gap", () => {
    const same = { ...bluefin, cost_mix_micros_per_min: { stt: 10_000, llm: 10_000, tts: 10_000, telephony: 10_000 } };
    const { container, rerender } = render(<CostSpreadCard customers={[same]} />);
    expect(container.textContent).toBe("");
    rerender(<CostSpreadCard customers={[same, { ...lantern, cost_mix_micros_per_min: same.cost_mix_micros_per_min }]} />);
    expect(container.textContent).toBe("");
  });
});
