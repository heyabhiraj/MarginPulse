/**
 * Pure helpers for S4 Invoices (UX spec §4 F3, §5 S4, §7). Every number comes from the verification row
 * (backend/app/verification.py), never from constants (R-25).
 */
import type { Step, StepState } from "../../../../components/Stepper";
import { day, int, periodLabel, signedInt, usd } from "../../../../lib/format";
import { CHARGED_OUTSIDE_REASON, type Invoice, type InvoiceDiff, type Me } from "../../../../lib/types";
import { MINUTES_VIEW, capitalUnit, type UnitView } from "../../../../lib/units";

export const DELIVERY_STILL_MISSING = "usage still not delivered";
export const DELIVERY_FAILED = "usage delivery failed";
/** Statuses where `verify_invoice` is a no-op, so Recheck is not offered. */
const FINAL = new Set<Invoice["status"]>(["paid", "not_checked"]);

/** "call" for minutes (Aurva), "usage" for every other unit: `your call ledger` / `your usage ledger`. */
export const ledgerWord = (view: UnitView): string => (view.unit === "minutes" ? "call" : "usage");
const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);
const diffOf = (inv: Invoice): InvoiceDiff => inv.diff_json ?? {};

/** `in_1QbAbc…` — enough to recognise; the full id is in the drawer and the title attribute. */
export const shortId = (id: string) => (id.length > 12 ? `${id.slice(0, 9)}…` : id);
export const customerOf = (inv: Invoice) => inv.customer ?? "Unknown customer";
export const periodOf = (inv: Invoice) =>
  inv.period_start && inv.period_end ? periodLabel(inv.period_start, inv.period_end) : null;

/** UX §7 hold banner. `1 invoice held — …` / `2 invoices held — …`. */
export function holdBanner(n: number, view: UnitView = MINUTES_VIEW): { lead: string; rest: string } {
  return { lead: `${n} ${plural(n, "invoice", "invoices")} held`, rest: ` — nothing is charged until it matches your ${ledgerWord(view)} ledger.` };
}

/** UX §7 waiting copy, with the right grammar for a single batch: `call batch` for Aurva, `usage batch` otherwise. */
export function waitingSentence(n: number, view: UnitView = MINUTES_VIEW): string {
  const batch = `${ledgerWord(view)} batch`;
  return n === 1
    ? `1 ${batch} is still on its way to Stripe. Checking again in 30s.`
    : `${int(n)} ${batch}es are still on their way to Stripe. Checking again in 30s.`;
}

/** The finance admin's reason, written into diff_json by `release_invoice`. */
export function releaseReasonOf(inv: Invoice): string | null {
  const r = diffOf(inv).release_reason;
  return typeof r === "string" && r ? r : null;
}

export const isChargedOutside = (inv: Invoice) => diffOf(inv).reason === CHARGED_OUTSIDE_REASON;
export const isMismatch = (inv: Invoice) => typeof diffOf(inv).delta_minutes === "number" && typeof diffOf(inv).delta_cents === "number";

/** Minutes Stripe has over the ledger (negative: the ledger is ahead); null when either side is unknown. */
export function minuteGap(inv: Invoice): number | null {
  const d = diffOf(inv);
  if (typeof d.delta_minutes === "number") return d.delta_minutes;
  if (inv.stripe_quantity == null || inv.ledger_quantity == null) return null;
  return inv.stripe_quantity - inv.ledger_quantity;
}

/** The plain-language cause for a held (or shadow-mismatched) invoice — UX §7 templates first. */
export function causeSentence(inv: Invoice, view: UnitView = MINUTES_VIEW): string | null {
  const d = diffOf(inv);
  if (d.reason === CHARGED_OUTSIDE_REASON) return "Stripe charged this invoice outside MarginPulse before it was verified.";
  if (d.reason === DELIVERY_STILL_MISSING) {
    return "Usage for this period still hadn't reached Stripe after the waiting time, so the invoice can't be verified yet.";
  }
  if (d.reason === DELIVERY_FAILED) {
    return `A ${ledgerWord(view)} batch for this period couldn't be delivered to Stripe, so Stripe is missing usage.`;
  }
  if (typeof d.reason === "string" && d.reason) return `MarginPulse couldn't verify this invoice: ${d.reason}.`;
  if (isMismatch(inv)) {
    const n = d.delta_minutes!;
    if (view.unit === "minutes") {
      if (n > 0) return `Stripe has ${int(n)} more minutes than your call ledger. No call record backs them.`;
      if (n < 0) return `Your call ledger has ${int(-n)} minutes Stripe didn't bill. They may still be on their way.`;
      return `The minutes match, but Stripe's usage amount is ${money(d.delta_cents!)} off your plan's price.`;
    }
    // Other units: the diff key stays `delta_minutes`, the words follow the company's unit.
    if (n > 0) return `Stripe has ${int(n)} more ${view.plural} than your usage ledger. No usage record backs them.`;
    if (n < 0) return `Your usage ledger has ${int(-n)} ${view.plural} Stripe didn't bill. They may still be on their way.`;
    return `The ${view.plural} match, but Stripe's usage amount is ${money(d.delta_cents!)} off your plan's price.`;
  }
  return null;
}

/** `+$2.00` / `−$2.00` / `$0.00`. */
export function money(cents: number): string {
  return cents > 0 ? `+${usd(cents)}` : usd(cents);
}

/**
 * The one-click correction (F3), or null when it can't help: only a held mismatch with a non-zero amount gap, and
 * never for an invoice Stripe already charged (R-21). The amount, and whether the line is a credit, come from
 * `delta_cents` (R-52). The line's own minutes wording is quoted only when the minutes point the same way as the
 * amount; otherwise (equal minutes, or a price-only gap) the footnote speaks of the amount, never "0 minutes".
 */
export function correctionOf(inv: Invoice, view: UnitView = MINUTES_VIEW): { cents: number; label: string; footnote: string } | null {
  if (inv.status !== "held" || isChargedOutside(inv) || !isMismatch(inv)) return null;
  const d = diffOf(inv);
  const cents = d.delta_cents!;
  if (cents === 0) return null;
  const amount = usd(Math.abs(cents));
  const credit = cents > 0; // Stripe charged more than the ledger's price → the correction credits it back
  const sameWay = Math.sign(d.delta_minutes!) === Math.sign(cents);
  const minutes = int(Math.abs(d.delta_minutes!));
  const seen = "Your customer sees it on the invoice.";
  let footnote: string;
  if (!sameWay) {
    footnote = `A correction adds a ${amount} ${credit ? "credit line" : "line"} to this draft invoice, so the usage amount matches your plan's price. ${seen}`;
  } else if (credit) {
    footnote = `A correction adds a credit line to this draft invoice: 'Correction: ${minutes} unverified ${view.plural} removed (MarginPulse)'. ${seen}`;
  } else {
    footnote = `A correction adds a line to this draft invoice: 'Correction: ${minutes} unbilled ${view.plural} added (MarginPulse)'. ${seen}`;
  }
  return { cents, label: `Apply ${amount} correction`, footnote };
}

export const canRecheck = (inv: Invoice) => !FINAL.has(inv.status);

/** Ruling R-41: only finance admins correct or release; a missing role fails safe. */
export type Gate = { ok: true } | { ok: false; why: string };
export const isFinance = (user: Me | null | undefined) => user?.role === "finance_admin";
export const correctGate = (user: Me | null | undefined): Gate =>
  isFinance(user) ? { ok: true } : { ok: false, why: "Only finance admins can apply corrections." };
export const releaseGate = (user: Me | null | undefined): Gate =>
  isFinance(user) ? { ok: true } : { ok: false, why: "Only finance admins can release invoices." };

/** Paid pills carry the card: `Paid ···4242`. */
export const statusLabelOf = (inv: Invoice) =>
  inv.status === "paid" && inv.card_last4 ? `Paid ···${inv.card_last4}` : undefined;

// --- stepper ----------------------------------------------------------------------------------------------

type Five = [StepState, StepState, StepState, StepState, StepState];

function states(inv: Invoice): Five {
  const d = diffOf(inv);
  const gap = minuteGap(inv);
  const charged = inv.card_last4 ? "done" : "pending";
  const mismatchStates = (): [StepState, StepState] => [
    gap ? "failed" : "done",
    typeof d.delta_cents === "number" && d.delta_cents !== 0 ? "failed" : "done",
  ];
  const released = releaseReasonOf(inv) != null;
  const finalizeFailed = Boolean(d.last_error);
  switch (inv.status) {
    case "verifying":
      return ["done", "running", "pending", "pending", "pending"];
    case "waiting":
      return ["running", "pending", "pending", "pending", "pending"];
    case "verified":
      return ["done", "done", "done", finalizeFailed ? "failed" : "running", "pending"];
    case "sent":
      return ["done", "done", "done", "done", "pending"];
    case "held": {
      if (isChargedOutside(inv)) return ["skipped", "skipped", "skipped", "done", d.stripe_status === "paid" ? "done" : "pending"];
      if (d.reason === DELIVERY_STILL_MISSING || d.reason === DELIVERY_FAILED) return ["failed", "pending", "pending", "pending", "pending"];
      if (d.reason) return [inv.ledger_quantity != null ? "done" : "pending", "failed", "pending", "pending", "pending"];
      return ["done", ...mismatchStates(), "pending", "pending"];
    }
    case "released":
      return ["done", "failed", "failed", finalizeFailed ? "failed" : "done", finalizeFailed ? "pending" : "running"];
    case "paid":
      return released ? ["done", "failed", "failed", "done", "done"] : ["done", "done", "done", "done", "done"];
    case "payment_failed":
      return released ? ["done", "failed", "failed", "done", "failed"] : ["done", "done", "done", "done", "failed"];
    case "not_checked":
      return ["skipped", "skipped", "skipped", charged, charged];
    case "shadow_match":
      return ["done", "done", "done", charged, charged];
    case "shadow_mismatch":
      if (d.reason) return ["failed", "pending", "pending", charged, charged];
      return ["done", ...mismatchStates(), charged, charged];
    default:
      return ["pending", "pending", "pending", "pending", "pending"];
  }
}

/** UX §5 S4 stepper: delivered → minutes → amount → finalized → paid, each with the numbers behind it. */
export function stepsOf(inv: Invoice, view: UnitView = MINUTES_VIEW): Step[] {
  const d = diffOf(inv);
  const st = states(inv);
  const gap = minuteGap(inv);
  const correction = inv.correction_cents ?? 0;

  let delivered: string | undefined;
  if (inv.status === "waiting" && typeof d.pending_batches === "number") delivered = waitingSentence(d.pending_batches, view);
  else if (inv.status === "not_checked") delivered = "No usage on this invoice";
  else if (isChargedOutside(inv)) delivered = "Not verified before Stripe charged it";
  else if (d.reason === DELIVERY_STILL_MISSING) delivered = "Usage still not delivered after the waiting time";
  else if (d.reason === DELIVERY_FAILED) delivered = `A ${ledgerWord(view)} batch failed to reach Stripe`;
  else if (inv.ledger_quantity != null && st[0] === "done") delivered = `${int(inv.ledger_quantity)} ledger ${view.plural} delivered to Stripe`;

  let minutes: string | undefined;
  if (inv.stripe_quantity != null && inv.ledger_quantity != null) {
    minutes = `Stripe ${int(inv.stripe_quantity)} · Ledger ${int(inv.ledger_quantity)}${gap ? ` · ${signedInt(gap)}` : ""}${
      gap && correction ? " · corrected" : ""
    }`;
  } else if (typeof d.reason === "string" && d.reason && !isChargedOutside(inv) && st[1] === "failed") {
    minutes = d.reason.charAt(0).toUpperCase() + d.reason.slice(1);
  }

  let amount: string | undefined;
  if (inv.stripe_amount_cents != null && inv.expected_amount_cents != null) {
    const stripe = inv.stripe_amount_cents + correction;
    const delta = stripe - inv.expected_amount_cents;
    amount = `Stripe ${usd(stripe)} · Expected ${usd(inv.expected_amount_cents)}${delta ? ` · ${money(delta)} (usage line)` : ""}`;
  }

  let finalized: string | undefined;
  if (st[3] === "failed" && d.last_error) finalized = `Stripe error: ${d.last_error}`;
  else if (isChargedOutside(inv)) finalized = "Finalized outside MarginPulse";
  else if (st[3] === "done") finalized = releaseReasonOf(inv) ? "Released without changes" : "Invoice finalized in Stripe";

  let paid: string | undefined;
  if (st[4] === "done") {
    const total = inv.invoice_total_cents != null ? usd(inv.invoice_total_cents) : null;
    const card = inv.card_last4 ? `card ···${inv.card_last4}` : null;
    paid = [total, card].filter(Boolean).join(" · ") || undefined;
  } else if (st[4] === "failed") {
    paid = "The card was declined. Stripe retries on its schedule.";
  } else if (inv.status === "sent") {
    paid = inv.due_date != null ? `Sent to the customer · due ${day(inv.due_date)}` : "Sent to the customer";
  }

  return [
    { state: st[0], title: "Usage delivered to Stripe", detail: delivered },
    { state: st[1], title: `${capitalUnit(view)} match`, detail: minutes },
    { state: st[2], title: "Amount matches", detail: amount },
    { state: st[3], title: "Finalized", detail: finalized },
    { state: st[4], title: "Paid", detail: paid },
  ];
}

// --- diff table -------------------------------------------------------------------------------------------

export type DiffRow = { label: string; stripe: string; ledger: string; diff: string | null; total?: boolean };

/** "Stripe draft vs call ledger" rows; null when there is nothing to compare yet. */
export function diffRows(inv: Invoice, view: UnitView = MINUTES_VIEW): DiffRow[] | null {
  if (inv.stripe_quantity == null && inv.ledger_quantity == null && inv.stripe_amount_cents == null) return null;
  const q = (n: number | null) => (n == null ? "—" : int(n));
  const c = (n: number | null) => (n == null ? "—" : usd(n));
  const rows: DiffRow[] = [];
  const gap = minuteGap(inv);
  rows.push({ label: capitalUnit(view), stripe: q(inv.stripe_quantity), ledger: q(inv.ledger_quantity), diff: gap ? signedInt(gap) : null });
  const usage =
    inv.stripe_amount_cents != null && inv.expected_amount_cents != null ? inv.stripe_amount_cents - inv.expected_amount_cents : null;
  rows.push({ label: "Usage line", stripe: c(inv.stripe_amount_cents), ledger: c(inv.expected_amount_cents), diff: usage ? money(usage) : null });
  const correction = inv.correction_cents ?? 0;
  if (correction) {
    rows.push({ label: "Correction", stripe: usd(correction), ledger: "—", diff: null });
    const charged = inv.stripe_amount_cents != null ? inv.stripe_amount_cents + correction : null;
    const left = charged != null && inv.expected_amount_cents != null ? charged - inv.expected_amount_cents : null;
    rows.push({ label: "Usage charged", stripe: c(charged), ledger: c(inv.expected_amount_cents), diff: left ? money(left) : null, total: true });
  }
  return rows;
}

// --- announcements ----------------------------------------------------------------------------------------

/** One sentence per invoice whose status changed between two polls (UX §8: meaningful changes only). */
export function statusChanges(
  prev: Map<string, Invoice["status"]>,
  next: Invoice[],
  label: (s: string) => string,
  view: UnitView = MINUTES_VIEW,
): string[] {
  const out: string[] = [];
  for (const inv of next) {
    const before = prev.get(inv.stripe_invoice_id);
    if (before === undefined || before === inv.status) continue;
    const who = customerOf(inv);
    if (inv.status === "held") out.push(`${who} invoice held. ${causeSentence(inv, view) ?? ""}`.trim());
    else if (inv.status === "paid") {
      out.push(`${who} invoice paid${inv.invoice_total_cents != null ? `, ${usd(inv.invoice_total_cents)}` : ""}.`);
    } else out.push(`${who} invoice: ${label(inv.status)}.`);
  }
  return out;
}

/** One line per status; minutes keep the call wording, other units say usage and their own unit. */
export const statusHelp = (view: UnitView): [Invoice["status"], string][] => [
  ["verifying", `Comparing Stripe usage with the ${ledgerWord(view)} ledger.`],
  ["waiting", `${view.unit === "minutes" ? "Call" : "Usage"} batches are still on their way to Stripe. Checks again in 30 s.`],
  ["verified", `${capitalUnit(view)} and amount match. MarginPulse finalizes and charges.`],
  ["sent", "Net-30: sent to your customer. They pay from the hosted invoice."],
  ["held", "Doesn't match. Nothing charges until a finance admin acts."],
  ["released", "A finance admin charged it without changes, with a reason."],
  ["paid", "Charged to the card on file."],
  ["payment_failed", "The card was declined. Stripe retries on its schedule."],
  ["not_checked", "No usage on this invoice, e.g. the first invoice from Checkout."],
  ["shadow_match", "Shadow mode: matched; charged as normal."],
  ["shadow_mismatch", "Shadow mode: didn't match; charged anyway and recorded."],
];
export const STATUS_HELP = statusHelp(MINUTES_VIEW);

export const NOT_CHECKED_TIP = "No usage on this invoice, e.g. the first invoice from Checkout.";

/** `Sent · due Jan 10` for a net-30 invoice that has gone out; without a due date, just `Sent`. */
export const sentLine = (inv: Invoice): string => (inv.due_date != null ? `Sent · due ${day(inv.due_date)}` : "Sent");

/** Stripe's hosted invoice page, only when it is a web link. */
export const hostedUrlOf = (inv: Invoice): string | null =>
  inv.hosted_invoice_url && /^https:\/\//.test(inv.hosted_invoice_url) ? inv.hosted_invoice_url : null;
