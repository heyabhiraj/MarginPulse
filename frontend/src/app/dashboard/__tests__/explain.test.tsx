import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ExplainCard } from "../_pulse/explain";

const explainMargin = vi.fn();
vi.mock("../../../lib/api", () => ({ explainMargin: (id: string) => explainMargin(id) }));

afterEach(() => {
  cleanup();
  explainMargin.mockReset();
});

describe("ExplainCard", () => {
  it("shows the explanation and what was sent", async () => {
    explainMargin.mockResolvedValue({ text: "Below the floor because of LLM cost.", model: "gemini-test", sent: { margin: "-6.4%" } });
    render(<ExplainCard customerId="c1" />);
    fireEvent.click(screen.getByRole("button", { name: /Explain/ }));
    expect(await screen.findByText("Below the floor because of LLM cost.")).toBeTruthy();
    expect(explainMargin).toHaveBeenCalledWith("c1");
    expect(screen.getByText("What was sent")).toBeTruthy();
    expect(screen.getByText(/-6\.4%/)).toBeTruthy();
  });

  it("shows the server's message when it is not switched on", async () => {
    explainMargin.mockRejectedValue(new Error("Explanations are not switched on for this server (GEMINI_API_KEY is not set)."));
    render(<ExplainCard customerId="c1" />);
    fireEvent.click(screen.getByRole("button", { name: /Explain/ }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("not switched on"));
  });
});
