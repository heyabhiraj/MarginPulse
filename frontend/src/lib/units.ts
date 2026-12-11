/**
 * Usage units on the dashboard (self-serve spec §4): what a quantity is called, what one price covers, and the
 * example charge the plan editor shows. Mirrors backend/app/units.py (`unit_spec`) and backend/app/money.py
 * (`line_cents`, `graduated_charge_cents`, `parse_usd_to_micros`) so the dashboard never shows a number Stripe
 * wouldn't charge. Integers only: tier prices are micros per display unit, charges are cents.
 */
import { int, usd } from "./format";
import type { Me, PlanTier, Unit, UnitSpec } from "./types";

/** How one unit reads: `per` meter units per price (1000 for tokens), the price suffix and the quantity words. */
export type UnitView = { unit: Unit; per: number; suffix: string; singular: string; plural: string };

const MICROS_PER_USD = 1_000_000;
const MICROS_PER_CENT = 10_000;
/** The highest tier price the plan builder takes (backend `TierIn`: at most $10,000 per display unit). */
export const MAX_TIER_MICROS = 10_000 * MICROS_PER_USD;
const DEFAULT_CUSTOM_LABEL = "unit";

const FIXED: Record<Exclude<Unit, "custom">, UnitView> = {
  minutes: { unit: "minutes", per: 1, suffix: "/min", singular: "minute", plural: "minutes" },
  tokens: { unit: "tokens", per: 1000, suffix: "/1K tokens", singular: "token", plural: "tokens" },
  requests: { unit: "requests", per: 1, suffix: "/request", singular: "request", plural: "requests" },
};

/** Minutes: Aurva's unit, and every tenant's until it picks one. */
export const MINUTES_VIEW: UnitView = FIXED.minutes;

/** The backend's English plural of a custom label: page → pages, box → boxes, query → queries. */
function pluralOf(label: string): string {
  if (/(s|x|z|ch|sh)$/.test(label)) return `${label}es`;
  if (/[^aeiou]y$/.test(label)) return `${label.slice(0, -1)}ies`;
  return `${label}s`;
}

/** The view of a unit (backend `unit_spec`); `label` is the singular custom label. No unit yet → minutes. */
export function unitView(unit: Unit | null | undefined, label?: string | null): UnitView {
  if (!unit) return MINUTES_VIEW;
  if (unit !== "custom") return FIXED[unit] ?? MINUTES_VIEW;
  const singular = (label ?? "").trim().split(/\s+/).filter(Boolean).join(" ") || DEFAULT_CUSTOM_LABEL;
  return { unit: "custom", per: 1, suffix: `/${singular}`, singular, plural: pluralOf(singular) };
}

/** The signed-in company's unit, from `/auth/me`'s `tenant`. A missing tenant or an unpicked unit reads as minutes. */
export function unitOf(me: Me | null | undefined): UnitView {
  const tenant = me?.tenant;
  if (!tenant?.usage_unit) return MINUTES_VIEW;
  return {
    unit: tenant.usage_unit,
    per: tenant.per,
    suffix: tenant.price_suffix,
    singular: tenant.singular,
    plural: tenant.plural,
  };
}

/** The view of a `unit` object from a margin or invoice response; absent (older payloads) reads as minutes. */
export function unitFromSpec(spec: UnitSpec | null | undefined): UnitView {
  if (!spec) return MINUTES_VIEW;
  return { unit: spec.unit, per: spec.per, suffix: spec.price_suffix, singular: spec.singular, plural: spec.plural };
}

/** The word after a quantity in dense places: "min" for minutes (as today), the plural otherwise ("tokens"). */
export const shortUnit = (view: UnitView, n?: number): string =>
  view.unit === "minutes" ? "min" : n === 1 ? view.singular : view.plural;

/** `"tokens"` → `"Tokens"`: column and tile labels. */
export const capitalUnit = (view: UnitView): string => view.plural.charAt(0).toUpperCase() + view.plural.slice(1);

/** `1030000` → `"1,030,000 tokens"`; minutes stay `"1,030 min"`. */
export function quantity(n: number, view: UnitView): string {
  return `${int(n)} ${view.unit === "minutes" ? "min" : n === 1 ? view.singular : view.plural}`;
}

/** What one price covers, for labels: "minute", "1K tokens", "request", "page". */
export function pricePer(view: UnitView): string {
  if (view.per === 1) return view.singular;
  if (view.per % 1000 === 0) return `${int(view.per / 1000)}K ${view.plural}`;
  return `${int(view.per)} ${view.plural}`;
}

// --- example charge ---------------------------------------------------------------------------------------

/**
 * Charge in cents for `quantity` meter units under graduated `tiers` priced per `per` meter units — the mirror of
 * the backend's `graduated_charge_cents`. Each tier line is rounded half up to the cent on its own, as Stripe does
 * (spike T0 Q1), and the charge is the sum of the rounded lines. BigInt, so a large quantity stays exact.
 * Usage beyond the last finite tier can't be priced and throws a RangeError (the backend raises too).
 */
export function exampleCharge(quantity: number, tiers: PlanTier[], per: number): number {
  if (!Number.isSafeInteger(quantity) || quantity < 0) throw new RangeError("quantity must be a whole number ≥ 0");
  if (!Number.isSafeInteger(per) || per < 1) throw new RangeError("per must be at least 1");
  const two = BigInt(2);
  const d = BigInt(per) * BigInt(MICROS_PER_CENT);
  let total = BigInt(0);
  let lower = 0;
  for (const tier of tiers) {
    const upper = tier.up_to == null ? quantity : Math.min(quantity, tier.up_to);
    const units = Math.max(0, upper - lower);
    if (units) total += (two * BigInt(units) * BigInt(tier.unit_amount_micros) + d) / (two * d);
    if (tier.up_to == null || quantity <= tier.up_to) return Number(total);
    lower = tier.up_to;
  }
  if (quantity > lower) throw new RangeError("quantity exceeds the highest finite tier");
  return Number(total);
}

/** The quantity each unit's live example prices: a typical small month. */
export const EXAMPLE_QUANTITY: Record<Unit, number> = { minutes: 1_000, tokens: 40_000, requests: 10_000, custom: 100 };

/** `"40,000 tokens → $0.08"`. The tiers must end with an unlimited tier (see `readTierDrafts`). */
export function exampleLine(tiers: PlanTier[], view: UnitView): string {
  const quantity = EXAMPLE_QUANTITY[view.unit] ?? EXAMPLE_QUANTITY.custom;
  const words = quantity === 1 ? view.singular : view.plural;
  return `${int(quantity)} ${words} → ${usd(exampleCharge(quantity, tiers, view.per))}`;
}

// --- typed dollars ----------------------------------------------------------------------------------------

/** `$1,000.50`, `0.002`, `.5`: an optional `$`, digits (thousands commas allowed), up to any decimals. */
const USD_TEXT = /^\$?\s*(\d{1,3}(?:,\d{3})+|\d*)(?:\.(\d*))?$/;

/**
 * Typed dollars → integer micros, exactly (no float maths): `"0.002"` → 2000. `null` for anything that isn't a
 * plain non-negative decimal with at most 6 decimals (the backend's `parse_usd_to_micros` rule).
 */
export function parseUsdToMicros(text: string): number | null {
  const match = USD_TEXT.exec(text.trim());
  if (!match) return null;
  const whole = match[1].replace(/,/g, "");
  const fraction = match[2] ?? "";
  if (!whole && !fraction) return null;
  if (fraction.length > 6) return null;
  const micros = Number(whole || "0") * MICROS_PER_USD + Number(fraction.padEnd(6, "0"));
  return Number.isSafeInteger(micros) ? micros : null;
}

/** Micros → plain dollars for an input field: 2000 → `0.002`, 120000 → `0.12`, 5000000 → `5`. */
export function microsToUsdText(micros: number): string {
  const m = Math.round(Math.abs(micros));
  const fraction = String(m % MICROS_PER_USD).padStart(6, "0").replace(/0+$/, "");
  return `${micros < 0 ? "-" : ""}${Math.floor(m / MICROS_PER_USD)}${fraction ? `.${fraction}` : ""}`;
}

// --- tier drafts (the TierEditor's text) ------------------------------------------------------------------

/** One tier row as typed: "Up to" in display units (blank = unlimited, last row only) and the price in dollars. */
export type TierDraft = { up_to: string; price: string };
export type TierDraftErrors = { up_to?: string; price?: string };

const COUNT_TEXT = /^(\d{1,3}(?:,\d{3})+|\d+)$/;

export function draftsFromTiers(tiers: PlanTier[]): TierDraft[] {
  return tiers.map((tier) => ({
    up_to: tier.up_to == null ? "" : int(tier.up_to),
    price: microsToUsdText(tier.unit_amount_micros),
  }));
}

/**
 * Typed rows → tiers, with one message per bad field. `tiers` is null until every row is valid: each "Up to" a
 * whole number above the one before, the last one blank (unlimited, the backend's TIERS_RULE), every price set.
 */
export function readTierDrafts(drafts: TierDraft[]): { tiers: PlanTier[] | null; errors: TierDraftErrors[] } {
  const tiers: PlanTier[] = [];
  let previous = 0;
  const errors = drafts.map((draft, index) => {
    const error: TierDraftErrors = {};
    const last = index === drafts.length - 1;
    const upText = draft.up_to.replace(/[\s_]/g, "");
    let upTo: number | null = null;
    if (!upText) {
      if (!last) error.up_to = "Enter where this tier ends.";
    } else if (last) {
      error.up_to = "Leave the last tier blank so it covers all remaining usage.";
    } else {
      const n = COUNT_TEXT.test(upText) ? Number(upText.replace(/,/g, "")) : Number.NaN;
      if (!Number.isSafeInteger(n) || n <= 0) error.up_to = "Enter a whole number above 0.";
      else if (n <= previous) error.up_to = `Must be more than ${int(previous)}.`;
      else upTo = previous = n;
    }

    const priceText = draft.price.trim();
    const micros = priceText ? parseUsdToMicros(priceText) : null;
    if (!priceText) error.price = "Enter a price.";
    else if (micros == null) error.price = "Use dollars with up to 6 decimals, e.g. 0.002.";
    else if (micros > MAX_TIER_MICROS) error.price = "Enter at most $10,000.";

    if (micros != null) tiers.push({ up_to: upTo, unit_amount_micros: micros });
    return error;
  });
  const ok = drafts.length > 0 && errors.every((e) => !e.up_to && !e.price);
  return { tiers: ok ? tiers : null, errors };
}
