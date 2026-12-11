/**
 * Pure helpers for Margin Pulse (S1) and Customer detail (S2). Everything shown comes from the API (ruling
 * R-25); these functions only sort, word and scale it.
 */
import { pct, pctCompact, usd } from "../../../lib/format";
import { mixParts, partValue } from "../../../components/CostMixBar";
import type { CostMix, Deal, MarginList, MarginSnapshot, MarginStatus } from "../../../lib/types";
import { MINUTES_VIEW, type UnitView } from "../../../lib/units";

// --- labels -----------------------------------------------------------------------------------------------

const COUNTRIES: Record<string, string> = { US: "United States", GB: "United Kingdom", UK: "United Kingdom" };
export const countryName = (code: string) => COUNTRIES[code.toUpperCase()] ?? code;

/** `standard` → `Standard`, `premium_v2` → `Premium v2`. Plan names are not in the margin payload. */
export const planName = (key: string) => key.replace(/[-_]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());

export const customerHref = (id: string) => `/dashboard/customers/${encodeURIComponent(id)}`;
export const dealHref = (id: string, kind?: "discount" | "reprice") =>
  `/dashboard/deals?customer=${encodeURIComponent(id)}${kind ? `&kind=${kind}` : ""}`;

/** Cents for a micros amount (usd() takes cents). */
export const microsToCents = (micros: number) => micros / 10_000;

export const hasUsage = (c: MarginSnapshot) => c.status !== "no_usage";

/** Anything to show yet? Customers can exist (seeded, onboarded) before their first call. */
export const hasCalls = (data: MarginList) => data.customers.some(hasUsage) || data.latest_calls.length > 0;

// --- sorting (worst margin first; R-13: no usage always last) ------------------------------------------------

export type SortKey = "name" | "plan" | "minutes" | "price" | "cost" | "margin" | "status";
export type SortDir = "asc" | "desc";
export type Sort = { key: SortKey; dir: SortDir };

export const DEFAULT_SORT: Sort = { key: "margin", dir: "asc" };

/** Direction a column starts in when first chosen: text and "worst first" ascend, amounts descend. */
export const firstDir = (key: SortKey): SortDir =>
  key === "minutes" || key === "price" || key === "cost" ? "desc" : "asc";

const STATUS_ORDER: MarginStatus[] = ["below_floor", "at_risk", "healthy", "no_usage"];

function sortValue(c: MarginSnapshot, key: SortKey): string | number | null {
  switch (key) {
    case "name":
      return c.name;
    case "plan":
      return planName(c.plan_key);
    case "minutes":
      return c.minutes;
    case "price":
      return c.price_micros_per_min;
    case "cost":
      return c.cost_micros_per_min;
    case "status":
      return STATUS_ORDER.indexOf(c.status);
    default:
      return c.margin_bps;
  }
}

export function sortCustomers(customers: MarginSnapshot[], sort: Sort): MarginSnapshot[] {
  const mul = sort.dir === "asc" ? 1 : -1;
  return [...customers].sort((a, b) => {
    // R-13: customers without usage sort last whatever the column or direction.
    if (hasUsage(a) !== hasUsage(b)) return hasUsage(a) ? -1 : 1;
    const va = sortValue(a, sort.key);
    const vb = sortValue(b, sort.key);
    if (va == null || vb == null) {
      if (va == null && vb != null) return 1;
      if (vb == null && va != null) return -1;
      return a.name.localeCompare(b.name);
    }
    const diff = typeof va === "string" ? va.localeCompare(String(vb)) : va - (vb as number);
    return diff * mul || a.name.localeCompare(b.name);
  });
}

// --- floor alert strip ----------------------------------------------------------------------------------

export type FloorAlert = { tone: "crit" | "warn"; customer: MarginSnapshot; more: number; rest: string };

const byMargin = (a: MarginSnapshot, b: MarginSnapshot) => (a.margin_bps ?? 0) - (b.margin_bps ?? 0);

/**
 * Below floor → `{name} is below your 25% floor (−6.4%).` naming the worst one plus "and N more".
 * Otherwise at risk → a quieter `{name} is close to your 25% floor (27.1%).` R-13: no usage never alerts.
 * `rest` is everything after the customer's name, so the name can be emphasised.
 */
export function floorAlert(customers: MarginSnapshot[], floorBps: number): FloorAlert | null {
  for (const [status, tone, verb] of [
    ["below_floor", "crit", "below"],
    ["at_risk", "warn", "close to"],
  ] as const) {
    const hits = customers.filter((c) => c.status === status && c.margin_bps != null).sort(byMargin);
    if (!hits.length) continue;
    const [worst] = hits;
    const more = hits.length - 1;
    const rest = `${more ? ` and ${more} more are` : " is"} ${verb} your ${pctCompact(floorBps)} floor (${pct(worst.margin_bps)}).`;
    return { tone, customer: worst, more, rest };
  }
  return null;
}

// --- live announcements (UX spec §8: only floor crossings, never every poll) ----------------------------------

/**
 * Sentences for customers that moved into or out of `below_floor` since the previous poll. The first poll
 * (`previous` null) is a baseline, not a crossing, so it says nothing.
 */
export function floorCrossings(
  previous: ReadonlyMap<string, MarginStatus> | null,
  customers: MarginSnapshot[],
  floorBps: number,
): string[] {
  if (!previous) return [];
  const floor = pctCompact(floorBps);
  const lines: string[] = [];
  for (const c of customers) {
    const wasBelow = previous.get(c.end_customer_id) === "below_floor";
    const isBelow = c.status === "below_floor";
    if (isBelow && !wasBelow) lines.push(`${c.name} is now below your ${floor} floor (${pct(c.margin_bps)}).`);
    else if (wasBelow && !isBelow) {
      lines.push(
        c.margin_bps == null
          ? `${c.name} is no longer below your ${floor} floor (no usage yet this period).`
          : `${c.name} is back above your ${floor} floor (${pct(c.margin_bps)}).`,
      );
    }
  }
  return lines;
}

export const statusMap = (customers: MarginSnapshot[]) =>
  new Map(customers.map((c) => [c.end_customer_id, c.status] as const));

// --- cost mix ---------------------------------------------------------------------------------------------

/**
 * Period totals in cents: whole dollars for Aurva (`$4,712`, as today); for other units cents while under $100, so a
 * token company's first events read `$0.08 billed · cost $0.06`, not `$0 billed · cost $0` (I3).
 */
export function totalUsd(cents: number, view: UnitView = MINUTES_VIEW): string {
  return view.unit !== "minutes" && Math.abs(cents) < 10_000 ? usd(cents) : usd(cents, { whole: true });
}

export const mixTotal = (mix: CostMix) => Object.values(mix).reduce((sum, v) => sum + v, 0);

/**
 * Whole-percent shares that always add up to exactly 100 (largest remainder), so a table can show a 100% total.
 * Plain rounding can add up to 99 or 101 (12.5 / 12.5 / 37.5 / 37.5 → 102). Ties go to the earlier component.
 * Keys are the drawn parts (`mixParts`): Aurva's four, or a company's own names plus a grouped "other".
 */
export function mixShares(mix: CostMix, view: UnitView = MINUTES_VIEW): Record<string, number> {
  const parts = mixParts(mix, view);
  const total = mixTotal(mix);
  const exact = parts.map((p) => (total > 0 ? (partValue(mix, p, parts) * 100) / total : 0));
  const shares = exact.map(Math.floor);
  let left = total > 0 ? 100 - shares.reduce((a, b) => a + b, 0) : 0;
  const byRemainder = parts.map((_, i) => i).sort((a, b) => exact[b] - shares[b] - (exact[a] - shares[a]) || a - b);
  for (const i of byRemainder) {
    if (left <= 0) break;
    shares[i] += 1;
    left -= 1;
  }
  return Object.fromEntries(parts.map((p, i) => [p.key, shares[i]]));
}

/**
 * One shared axis for every customer's bar: the largest cost rounded up to the next $0.02 (4 even ticks). Costs
 * outside the voice range ($0.01 – $1 per unit) use a step of a fifth of their order of magnitude instead.
 */
export function mixScale(maxMicros: number): number {
  let step = 20_000;
  if (maxMicros > 0 && (maxMicros < 10_000 || maxMicros > 1_000_000)) {
    step = Math.max(1, Math.pow(10, Math.floor(Math.log10(maxMicros))) / 5);
  }
  return Math.max(step, Math.ceil(maxMicros / step) * step);
}

// --- deal history (S2) ------------------------------------------------------------------------------------

export function requestText(deal: Deal): string {
  const p = deal.params;
  if ("plan_key" in p) return `Change plan → ${planName(p.plan_key)}`;
  return `${p.percent_off}% discount · ${p.duration === "forever" ? "every invoice" : "next invoice"}`;
}

/** `10m 52s` */
export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}
