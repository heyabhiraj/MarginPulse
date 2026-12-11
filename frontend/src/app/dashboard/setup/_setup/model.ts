import { int, pctCompact, usdPerUnit } from "../../../../lib/format";
import type { EnforcementMode, SetupCheck, SetupStatus } from "../../../../lib/types";
import { MINUTES_VIEW, quantity, type UnitView } from "../../../../lib/units";

/** Which live checks belong to which Setup step (UX spec S6). Unknown keys join step 1. */
export const STEP_CHECKS: Record<1 | 2 | 3, SetupCheck["key"][]> = {
  1: ["stripe", "meter"],
  2: ["plans"],
  3: ["first_call", "meter_delivery"],
};
const PLACED = new Set<string>([...STEP_CHECKS[1], ...STEP_CHECKS[2], ...STEP_CHECKS[3], "webhooks"]);

export function checksFor(checks: SetupCheck[], step: 1 | 2 | 3): SetupCheck[] {
  const keys = STEP_CHECKS[step];
  const mine = checks.filter((c) => keys.includes(c.key));
  return step === 1 ? [...mine, ...checks.filter((c) => !PLACED.has(c.key))] : mine;
}

export const allOk = (checks: SetupCheck[]) => checks.length > 0 && checks.every((c) => c.ok);

/** `372` → `6 min`; `45` → `45 s`; `4500` → `1 h 15 min`. */
export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  const h = Math.floor(s / 3600);
  const m = Math.round((s % 3600) / 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}

/**
 * `floor 25% · notice 14 days · default cost $0.060/min · min history 500 min` (Aurva); in the company's unit
 * otherwise: `default cost $0.060/1K tokens · min history 500 tokens` (the policy's fields are per display unit and
 * in billable units, despite their `_min` names).
 */
export function policyLine(policy: SetupStatus["policy"], view: UnitView = MINUTES_VIEW): string {
  return [
    `floor ${pctCompact(policy.floor_bps)}`,
    `notice ${int(policy.notice_days)} ${policy.notice_days === 1 ? "day" : "days"}`,
    `default cost ${usdPerUnit(policy.default_cost_micros_per_min, view.unit)}${view.suffix}`,
    `min history ${quantity(policy.min_basis_minutes, view)}`,
  ].join(" · ");
}

/** The ledger invoices are checked against: Aurva's "call ledger", every other unit's "usage ledger". */
export const ledgerName = (view: UnitView) => (view.unit === "minutes" ? "call ledger" : "usage ledger");

/** What each mode does, in the company's words (I2: a token company never reads "call ledger"). */
export function modeCopy(mode: EnforcementMode, view: UnitView = MINUTES_VIEW): string {
  return mode === "shadow"
    ? "Shadow mode: MarginPulse records what it would block or hold, but doesn't stop anything."
    : `Enforce: discounts below the floor need an override, and invoices that don't match the ${ledgerName(view)} are held.`;
}

/** The mode-change toast's sentence. */
export function modeToast(mode: EnforcementMode, view: UnitView = MINUTES_VIEW): string {
  return mode === "shadow"
    ? "MarginPulse records what it would block or hold, but doesn't stop anything."
    : `Discounts below the floor need an override; invoices that don't match the ${ledgerName(view)} are held.`;
}

/**
 * The backend words the first-usage check for calls ("First call received 4s ago", "Waiting for your first call…");
 * a self-serve company reads it as usage. Anything else passes through verbatim.
 */
export function usageCheckDetail(detail: string): string {
  return detail.replace(/^First call received/, "First usage received").replace(/^Waiting for your first call…$/, "Waiting for your first usage event…");
}
