import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import Home from "../page";

afterEach(cleanup);

describe("marketing homepage", () => {
  it("leads with the Margin Guard pitch and links to the dashboard", () => {
    render(<Home />);

    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading.textContent).toBe("Your voice agents are priced per minute. Your costs aren't.");
    expect(
      screen.getByText("MarginPulse makes sure no minute is sold below cost and no invoice goes out wrong."),
    ).toBeTruthy();
    expect(screen.getByRole("link", { name: /open dashboard/i }).getAttribute("href")).toBe("/dashboard");
    expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeTruthy();
  });

  it("keeps the FAQs, with the Margin Guard answers", () => {
    render(<Home />);

    const faq = screen.getByRole("region", { name: /before you dive in/i });
    expect(within(faq).getByText(/what does marginpulse check/i)).toBeTruthy();
    expect(within(faq).getByText(/what happens in shadow mode/i)).toBeTruthy();
    expect(within(faq).getByText(/is the demo data real/i)).toBeTruthy();
    expect(within(faq).getByText(/quick check from a csv/i)).toBeTruthy();
  });
});
