import { describe, expect, it } from "vitest";
import { tierLine } from "../../lib/plans";

describe("tierLine (M4)", () => {
  it("says min on every segment and prices per minute with 3 decimals, like MathCard (UX spec §7)", () => {
    expect(
      tierLine([
        { up_to: 10_000, unit_amount_cents: 12 },
        { up_to: 50_000, unit_amount_cents: 10 },
        { up_to: null, unit_amount_cents: 9 },
      ]),
    ).toBe("first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090");
  });

  it("keeps sub-cent prices and reads a single open tier as every minute", () => {
    expect(tierLine([{ up_to: 1_000, unit_amount_cents: 12.5 }, { up_to: null, unit_amount_cents: 8 }])).toBe(
      "first 1,000 min @ $0.125 · after that @ $0.080",
    );
    expect(tierLine([{ up_to: null, unit_amount_cents: 11 }])).toBe("every min @ $0.110");
  });
});
