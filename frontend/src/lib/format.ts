/**
 * Number, money and date formatting (UX spec §7): `$0.125/min` uses 3 decimals, totals 2, thousands separators,
 * and U+2212 (−) for negatives. Integer maths throughout so rounding matches the backend (ROUND_HALF_UP,
 * away from zero on the magnitude).
 */

import type { Unit } from "./types";

export const MINUS = "−";
export const DASH = "—";

const groups = (n: number) => Math.trunc(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
/** Round |n| / divisor half-up, returning a non-negative integer. */
const roundAbs = (n: number, divisor: number) => Math.round(Math.abs(n) / divisor);
const sign = (negative: boolean, magnitude: number) => (negative && magnitude !== 0 ? MINUS : "");

/** Cents → `$4,712.00` (`{ whole: true }` → `$4,712`). */
export function usd(cents: number, opts: { whole?: boolean } = {}): string {
  if (opts.whole) {
    const dollars = roundAbs(cents, 100);
    return `${sign(cents < 0, dollars)}$${groups(dollars)}`;
  }
  const c = Math.round(Math.abs(cents));
  return `${sign(cents < 0, c)}$${groups(Math.floor(c / 100))}.${String(c % 100).padStart(2, "0")}`;
}

/** Micros per minute → `$0.125` (append `/min` at the call site). */
export function usdPerMin(micros: number): string {
  const thousandths = roundAbs(micros, 1000);
  return `${sign(micros < 0, thousandths)}$${groups(Math.floor(thousandths / 1000))}.${String(thousandths % 1000).padStart(3, "0")}`;
}

/**
 * Micros per display unit → a price without suffix. Minutes keep `usdPerMin` (3 decimals, UX spec §7); other units
 * are exact: at least 3 decimals, more only when the price has them (`2000` → `$0.002`, `1500` → `$0.0015`), since a
 * token price rounded to 3 decimals would hide what Stripe charges.
 */
export function usdPerUnit(micros: number, unit: Unit): string {
  if (unit === "minutes") return usdPerMin(micros);
  const m = Math.round(Math.abs(micros));
  const fraction = String(m % 1_000_000).padStart(6, "0").replace(/^(\d{3}\d*?)0+$/, "$1"); // keep 3, drop the rest of the zeros
  return `${sign(micros < 0, m)}$${groups(Math.floor(m / 1_000_000))}.${fraction}`;
}

/** Basis points → `−6.4%` (one decimal); `—` for null. */
export function pct(bps: number | null | undefined): string {
  if (bps == null || !Number.isFinite(bps)) return DASH;
  const tenths = roundAbs(bps, 10);
  return `${sign(bps < 0, tenths)}${Math.floor(tenths / 10)}.${tenths % 10}%`;
}

/** Like `pct` but drops a trailing `.0` — for policy values: `2500` → `25%`, `2750` → `27.5%`. */
export function pctCompact(bps: number | null | undefined): string {
  return pct(bps).replace(/\.0%$/, "%");
}

/** `40120` → `40,120`. */
export function int(n: number): string {
  const r = Math.round(n);
  return `${sign(r < 0, r)}${groups(Math.abs(r))}`;
}

/** `20` → `+20`, `-20` → `−20`, `0` → `0` — for differences such as Stripe vs ledger minutes. */
export function signedInt(n: number): string {
  return n > 0 ? `+${int(n)}` : int(n);
}

// --- dates (unix seconds or ISO strings, ruling R-15) ----------------------------------------------------

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** An ISO date-time with no `Z` or `±hh:mm` offset, e.g. SQLite's naive `2026-12-10T14:02:00` (or with a space). */
const NAIVE_ISO = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)$/;

/**
 * A unix-seconds number or an ISO string → Date. The API's times are UTC, but SQLite hands back naive datetimes
 * that some endpoints send without an offset — read those as UTC, not as the viewer's local time.
 */
export function toDate(value: number | string | Date): Date {
  if (value instanceof Date) return value;
  if (typeof value === "number") return new Date(value * 1000);
  const naive = NAIVE_ISO.exec(value.trim());
  return new Date(naive ? `${naive[1]}T${naive[2]}Z` : value);
}

/** `Jan 10` — for tables. */
export const day = (value: number | string | Date) => {
  const d = toDate(value);
  return `${MONTHS[d.getMonth()]} ${d.getDate()}`;
};

/** `Jan 10, 2027` — for sentences. */
export const dayYear = (value: number | string | Date) => `${day(value)}, ${toDate(value).getFullYear()}`;

/** `14:02` local time. */
export const clock = (value: number | string | Date) => {
  const d = toDate(value);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};

/** Hover title with zone: `Jan 10, 2027 14:02 (Europe/London)`. */
export function timeTitle(value: number | string | Date): string {
  let zone = "local time";
  try {
    zone = Intl.DateTimeFormat().resolvedOptions().timeZone || zone;
  } catch {
    /* keep default */
  }
  return `${dayYear(value)} ${clock(value)} (${zone})`;
}

/** `Dec 10 – Jan 10`. */
export const periodLabel = (start: number | string | Date, end: number | string | Date) => `${day(start)} – ${day(end)}`;

/** Milliseconds elapsed → `just now`, `12s ago`, `3 min ago`. */
export function ago(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 1) return "just now";
  if (s < 60) return `${s}s ago`;
  return `${Math.round(s / 60)} min ago`;
}
