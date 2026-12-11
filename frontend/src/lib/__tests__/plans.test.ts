import { describe, expect, it } from "vitest";
import { collectionLine, feeLine, stripeUrl, tierLine } from "../../lib/plans";
import { unitView } from "../../lib/units";
import type { Plan, PlanTier } from "../../lib/types";

/** Aurva's Standard plan as `GET /plans` sends it since Task 5: micros per minute. */
const STANDARD_MICROS: PlanTier[] = [
  { up_to: 10_000, unit_amount_micros: 120_000 },
  { up_to: 50_000, unit_amount_micros: 100_000 },
  { up_to: null, unit_amount_micros: 90_000 },
];
const TOKENS: PlanTier[] = [
  { up_to: 1_000_000, unit_amount_micros: 2_000 },
  { up_to: null, unit_amount_micros: 1_500 },
];
const tokensView = unitView("tokens");

describe("tierLine (M4)", () => {
  it("says min on every segment and prices per minute with 3 decimals, like MathCard (UX spec §7)", () => {
    expect(tierLine(STANDARD_MICROS)).toBe("first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090");
    expect(tierLine(STANDARD_MICROS, unitView("minutes"))).toBe(
      "first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090",
    );
  });

  it("keeps sub-cent prices and reads a single open tier as every minute", () => {
    expect(
      tierLine([
        { up_to: 1_000, unit_amount_micros: 125_000 },
        { up_to: null, unit_amount_micros: 80_000 },
      ]),
    ).toBe("first 1,000 min @ $0.125 · after that @ $0.080");
    expect(tierLine([{ up_to: null, unit_amount_micros: 110_000 }])).toBe("every min @ $0.110");
  });

  it("names other units and prices them per display unit with the suffix", () => {
    expect(tierLine(TOKENS, tokensView)).toBe("first 1,000,000 tokens @ $0.002/1K tokens · after that @ $0.0015/1K tokens");
    expect(tierLine([{ up_to: null, unit_amount_micros: 2_000 }], tokensView)).toBe("every token @ $0.002/1K tokens");
    expect(
      tierLine(
        [
          { up_to: 1, unit_amount_micros: 50_000 },
          { up_to: 500, unit_amount_micros: 40_000 },
          { up_to: null, unit_amount_micros: 30_000 },
        ],
        unitView("custom", "page"),
      ),
    ).toBe("first 1 page @ $0.050/page · next 499 pages @ $0.040/page · after that @ $0.030/page");
  });
});

describe("plan facts", () => {
  const plan = (overrides: Partial<Plan> = {}): Plan => ({
    plan_key: "growth",
    name: "Growth",
    version: 1,
    platform_fee_cents: 50_000,
    tiers: TOKENS,
    collection: { method: "charge_automatically", days_until_due: null },
    stripe: { product_id: "prod_1", platform_price_id: null, metered_price_id: "price_1" },
    ...overrides,
  });

  it("feeLine and collectionLine", () => {
    expect(feeLine(plan())).toBe("+ $500/month platform fee");
    expect(feeLine(plan({ platform_fee_cents: 0 }))).toBe("No platform fee");
    expect(collectionLine(plan().collection)).toBe("Card");
    expect(collectionLine({ method: "send_invoice", days_until_due: 30 })).toBe("Invoice, net 30");
    expect(collectionLine({ method: "send_invoice", days_until_due: null })).toBe("Invoice, net 30");
  });

  it("stripeUrl opens the test-mode object in the company's Stripe dashboard", () => {
    expect(stripeUrl("prices", "price_1Abc", "acct_1Acme")).toBe("https://dashboard.stripe.com/acct_1Acme/test/prices/price_1Abc");
    expect(stripeUrl("products", "prod_1Abc", null)).toBe("https://dashboard.stripe.com/test/products/prod_1Abc");
  });
});
