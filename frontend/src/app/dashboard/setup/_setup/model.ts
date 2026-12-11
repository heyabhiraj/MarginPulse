import { int, pctCompact, usdPerMin } from "../../../../lib/format";
import type { SetupCheck, SetupStatus } from "../../../../lib/types";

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

/** `floor 25% · notice 14 days · default cost $0.060/min · min history 500 min`. */
export function policyLine(policy: SetupStatus["policy"]): string {
  return [
    `floor ${pctCompact(policy.floor_bps)}`,
    `notice ${int(policy.notice_days)} ${policy.notice_days === 1 ? "day" : "days"}`,
    `default cost ${usdPerMin(policy.default_cost_micros_per_min)}/min`,
    `min history ${int(policy.min_basis_minutes)} min`,
  ].join(" · ");
}

export const MODE_COPY = {
  shadow: "Shadow mode: MarginPulse records what it would block or hold, but doesn't stop anything.",
  enforce: "Enforce: discounts below the floor need an override, and invoices that don't match the call ledger are held.",
} as const;
