import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import Home from "../page";

afterEach(cleanup);

describe("marketing homepage", () => {
  it("introduces the product and links to the dashboard", () => {
    render(<Home />);

    expect(screen.getByRole("heading", { name: /know what every customer actually earns/i })).toBeTruthy();
    expect(screen.getByRole("link", { name: /open dashboard/i }).getAttribute("href")).toBe("/dashboard");
    expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeTruthy();
  });

  it("includes the FAQs and keeps product assumptions explicit", () => {
    render(<Home />);

    const faq = screen.getByRole("region", { name: /before you dive in/i });
    expect(within(faq).getByText(/does the pricing simulator predict churn/i)).toBeTruthy();
    expect(within(faq).getByText(/is the sample data real/i)).toBeTruthy();
  });
});
