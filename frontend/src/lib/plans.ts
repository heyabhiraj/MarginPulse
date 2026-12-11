/**
 * Plain-language pricing for a plan from `GET /plans` (ruling R-48). Tiers are graduated and `up_to` is the
 * cumulative count where a tier ends, so the second tier of 10,000 / 50,000 / ∞ covers the next 40,000. Tier prices
 * are micros per display unit (self-serve spec §4).
 */
import { int, usd, usdPerMin, usdPerUnit } from "./format";
import type { Collection, Plan, PlanTier } from "./types";
import { MINUTES_VIEW, type UnitView } from "./units";

/**
 * Minutes (Aurva, and the default): `"first 10,000 min @ $0.120 · next 40,000 min @ $0.100 · after that @ $0.090"`.
 * Other units name the quantity and price per display unit with the suffix:
 * `"first 1,000,000 tokens @ $0.002/1K tokens · after that @ $0.0015/1K tokens"`.
 */
export function tierLine(tiers: PlanTier[], view: UnitView = MINUTES_VIEW): string {
  const minutes = view.unit === "minutes";
  const price = (micros: number) => (minutes ? usdPerMin(micros) : `${usdPerUnit(micros, view.unit)}${view.suffix}`);
  const count = (n: number) => (minutes ? `${int(n)} min` : `${int(n)} ${n === 1 ? view.singular : view.plural}`);
  const every = minutes ? "every min" : `every ${view.singular}`;
  let previous = 0;
  return tiers
    .map((tier, index) => {
      const at = price(tier.unit_amount_micros);
      let part: string;
      if (tier.up_to == null) part = index === 0 ? `${every} @ ${at}` : `after that @ ${at}`;
      else if (index === 0) part = `first ${count(tier.up_to)} @ ${at}`;
      else part = `next ${count(tier.up_to - previous)} @ ${at}`;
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

/** Net days when a plan sends invoices and the backend gave none (backend `DEFAULT_DAYS_UNTIL_DUE`). */
export const DEFAULT_NET_DAYS = 30;

/** How a plan's customers pay: `"Card"` or `"Invoice, net 30"`. */
export function collectionLine(collection: Collection): string {
  if (collection.method === "send_invoice") return `Invoice, net ${collection.days_until_due ?? DEFAULT_NET_DAYS}`;
  return "Card";
}

/**
 * A Stripe object in the company's test-mode dashboard. The account segment is left out when the account id is
 * unknown (a restricted key without account access, or a seeded tenant on the platform key): Stripe then opens the
 * signed-in account.
 */
export function stripeUrl(kind: "prices" | "products", id: string, accountId: string | null | undefined): string {
  const account = accountId ? `${encodeURIComponent(accountId)}/` : "";
  return `https://dashboard.stripe.com/${account}test/${kind}/${encodeURIComponent(id)}`;
}
