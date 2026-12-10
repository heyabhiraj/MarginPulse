/**
 * Plain-language pricing for a plan from `GET /plans` (ruling R-48). Tiers are graduated and `up_to` is the
 * cumulative minute count where a tier ends, so the second tier of 10,000 / 50,000 / ∞ covers the next 40,000.
 */
import { int, usd, usdPerMin } from "./format";
import type { Plan, PlanTier } from "./types";

/** Cents per minute → micros per minute, for the 3-decimal per-minute price (UX spec §7, as in MathCard). */
const CENT_MICROS = 10_000;

/** `"first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090"`. */
export function tierLine(tiers: PlanTier[]): string {
  let previous = 0;
  return tiers
    .map((tier, index) => {
      const price = usdPerMin(tier.unit_amount_cents * CENT_MICROS);
      let part: string;
      if (tier.up_to == null) part = index === 0 ? `every min @ ${price}` : `after that @ ${price}`;
      else if (index === 0) part = `first ${int(tier.up_to)} min @ ${price}`;
      else part = `next ${int(tier.up_to - previous)} min @ ${price}`;
      if (tier.up_to != null) previous = tier.up_to;
      return part;
    })
    .join(" · ");
}

/** `"+ $500/month platform fee"`; whole dollars unless the fee has cents. */
export function feeLine(plan: Plan): string {
  if (!plan.platform_fee_cents) return "No platform fee";
  const fee = usd(plan.platform_fee_cents, { whole: plan.platform_fee_cents % 100 === 0 });
  return `+ ${fee}/month platform fee`;
}
