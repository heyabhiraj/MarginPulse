import { describe, expect, it } from "vitest";

import { usdPerUnit } from "../format";
import {
  EXAMPLE_QUANTITY,
  draftsFromTiers,
  exampleCharge,
  exampleLine,
  parseUsdToMicros,
  pricePer,
  readTierDrafts,
  unitOf,
  unitView,
} from "../units";
import type { Me, PlanTier, TenantSummary } from "../types";

const TOKENS: PlanTier[] = [
  { up_to: 1_000_000, unit_amount_micros: 2_000 },
  { up_to: null, unit_amount_micros: 1_500 },
];
const STANDARD: PlanTier[] = [
  { up_to: 10_000, unit_amount_micros: 120_000 },
  { up_to: 50_000, unit_amount_micros: 100_000 },
  { up_to: null, unit_amount_micros: 90_000 },
];

const tenant = (overrides: Partial<TenantSummary> = {}): TenantSummary => ({
  id: "acme-legal-x7k2",
  name: "Acme Legal",
  source: "self_serve",
  usage_unit: "tokens",
  unit_label: null,
  per: 1000,
  price_suffix: "/1K tokens",
  singular: "token",
  plural: "tokens",
  stripe_connected: true,
  stripe_account_id: "acct_1Acme",
  features: { cancel_at_source: false, usage_alerts: false, quotes: false },
  ...overrides,
});
const me = (t?: TenantSummary): Me => ({ email: "owner@acme.example", customer_id: "acme-legal-x7k2", role: "finance_admin", tenant: t });

describe("exampleCharge (mirror of backend graduated_charge_cents)", () => {
  it("rounds each tier line half up to the cent, like Stripe (spike T0 table)", () => {
    expect(exampleCharge(40_000, [{ up_to: null, unit_amount_micros: 2_000 }], 1000)).toBe(8);
    expect(exampleCharge(1_030_000, TOKENS, 1000)).toBe(205);
    expect(exampleCharge(2_500, TOKENS, 1000)).toBe(1);
  });

  it("rounds per line, not the total: two half-cent lines are 2¢, not 1¢", () => {
    const halves: PlanTier[] = [
      { up_to: 2_500, unit_amount_micros: 2_000 },
      { up_to: null, unit_amount_micros: 2_000 },
    ];
    expect(exampleCharge(5_000, halves, 1000)).toBe(2);
  });

  it("gives Aurva's whole-cent minute amounts unchanged", () => {
    expect(exampleCharge(40_120, STANDARD, 1)).toBe(421_200);
    expect(exampleCharge(0, STANDARD, 1)).toBe(0);
    expect(exampleCharge(10_000, STANDARD, 1)).toBe(120_000);
  });

  it("stays exact past 2^53 in the intermediate product", () => {
    // 9,007,199,254,740,991 × 5,000 micros is exactly x.5¢ but not a double: float maths rounds it down to …495.
    expect(exampleCharge(Number.MAX_SAFE_INTEGER, [{ up_to: null, unit_amount_micros: 5_000 }], 1)).toBe(4_503_599_627_370_496);
    expect(exampleCharge(Number.MAX_SAFE_INTEGER, [{ up_to: null, unit_amount_micros: 1 }], 1)).toBe(900_719_925_474);
  });

  it("refuses usage beyond the last finite tier instead of dropping it", () => {
    expect(() => exampleCharge(20, [{ up_to: 10, unit_amount_micros: 1_000 }], 1)).toThrow(RangeError);
  });
});

describe("usdPerUnit", () => {
  it("keeps 3 decimals per minute and shows exact sub-cent prices for other units", () => {
    expect(usdPerUnit(2_000, "tokens")).toBe("$0.002");
    expect(usdPerUnit(1_500, "tokens")).toBe("$0.0015");
    expect(usdPerUnit(166_667, "minutes")).toBe("$0.167");
    expect(usdPerUnit(120_000, "requests")).toBe("$0.120");
    expect(usdPerUnit(1_234_567, "custom")).toBe("$1.234567");
    expect(usdPerUnit(2_500_000_000, "tokens")).toBe("$2,500.000");
    expect(usdPerUnit(-1_500, "tokens")).toBe("−$0.0015");
  });
});

describe("parseUsdToMicros", () => {
  it("parses dollars with up to 6 decimals exactly", () => {
    expect(parseUsdToMicros("0.002")).toBe(2_000);
    expect(parseUsdToMicros("0.0015")).toBe(1_500);
    expect(parseUsdToMicros(" $0.12 ")).toBe(120_000);
    expect(parseUsdToMicros("1")).toBe(1_000_000);
    expect(parseUsdToMicros(".5")).toBe(500_000);
    expect(parseUsdToMicros("1,000.50")).toBe(1_000_500_000);
    expect(parseUsdToMicros("0.000001")).toBe(1);
  });

  it("rejects more than 6 decimals, negatives and anything that is not a plain decimal", () => {
    expect(parseUsdToMicros("0.0000001")).toBeNull();
    for (const text of ["", " ", ".", "-1", "1e3", "abc", "0.1.2", "$", "1,00"]) {
      expect(parseUsdToMicros(text)).toBeNull();
    }
  });
});

describe("unit views", () => {
  it("unitOf reads the tenant and falls back to minutes", () => {
    expect(unitOf(me(tenant()))).toEqual({ unit: "tokens", per: 1000, suffix: "/1K tokens", singular: "token", plural: "tokens" });
    const minutes = { unit: "minutes", per: 1, suffix: "/min", singular: "minute", plural: "minutes" };
    expect(unitOf(null)).toEqual(minutes);
    expect(unitOf(undefined)).toEqual(minutes);
    expect(unitOf(me())).toEqual(minutes);
    expect(unitOf(me(tenant({ usage_unit: null })))).toEqual(minutes);
  });

  it("unitView mirrors the backend's unit_spec, including custom plurals", () => {
    expect(unitView("requests")).toEqual({ unit: "requests", per: 1, suffix: "/request", singular: "request", plural: "requests" });
    expect(unitView("custom", "page")).toEqual({ unit: "custom", per: 1, suffix: "/page", singular: "page", plural: "pages" });
    expect(unitView("custom", "box").plural).toBe("boxes");
    expect(unitView("custom", "query").plural).toBe("queries");
    expect(unitView("custom", "  legal   brief ").singular).toBe("legal brief");
    expect(unitView("custom", null).singular).toBe("unit");
  });

  it("pricePer names what one price covers", () => {
    expect(pricePer(unitView("tokens"))).toBe("1K tokens");
    expect(pricePer(unitView("minutes"))).toBe("minute");
    expect(pricePer(unitView("custom", "page"))).toBe("page");
  });

  it("exampleLine prices the example quantity of each unit", () => {
    expect(EXAMPLE_QUANTITY).toEqual({ minutes: 1_000, tokens: 40_000, requests: 10_000, custom: 100 });
    expect(exampleLine([{ up_to: null, unit_amount_micros: 2_000 }], unitView("tokens"))).toBe("40,000 tokens → $0.08");
    expect(exampleLine(STANDARD, unitView("minutes"))).toBe("1,000 minutes → $120.00");
    expect(exampleLine([{ up_to: null, unit_amount_micros: 50_000 }], unitView("custom", "page"))).toBe("100 pages → $5.00");
  });
});

describe("tier drafts", () => {
  it("round-trips plan tiers through the editor's text", () => {
    const drafts = draftsFromTiers(TOKENS);
    expect(drafts).toEqual([
      { up_to: "1,000,000", price: "0.002" },
      { up_to: "", price: "0.0015" },
    ]);
    expect(readTierDrafts(drafts)).toEqual({ tiers: TOKENS, errors: [{}, {}] });
    expect(draftsFromTiers(STANDARD)[0]).toEqual({ up_to: "10,000", price: "0.12" });
  });

  it("reads a blank last Up to as unlimited and asks for every other one", () => {
    const result = readTierDrafts([
      { up_to: "", price: "0.002" },
      { up_to: "", price: "" },
    ]);
    expect(result.tiers).toBeNull();
    expect(result.errors).toEqual([{ up_to: "Enter where this tier ends." }, { price: "Enter a price." }]);
  });

  it("needs rising limits, an unlimited last tier and valid prices", () => {
    const result = readTierDrafts([
      { up_to: "1000", price: "0.0000001" },
      { up_to: "1000", price: "abc" },
      { up_to: "5000", price: "0.001" },
    ]);
    expect(result.tiers).toBeNull();
    expect(result.errors).toEqual([
      { price: "Use dollars with up to 6 decimals, e.g. 0.002." },
      { up_to: "Must be more than 1,000.", price: "Use dollars with up to 6 decimals, e.g. 0.002." },
      { up_to: "Leave the last tier blank so it covers all remaining usage." },
    ]);
    expect(readTierDrafts([{ up_to: "", price: "10001" }]).errors).toEqual([{ price: "Enter at most $10,000." }]);
    expect(readTierDrafts([{ up_to: "0", price: "1" }, { up_to: "", price: "1" }]).errors[0]).toEqual({
      up_to: "Enter a whole number above 0.",
    });
  });
});
