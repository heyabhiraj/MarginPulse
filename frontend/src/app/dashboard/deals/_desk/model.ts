/**
 * Pure helpers for the Deal Desk (S3). Every number shown comes from the API (ruling R-25); these functions only
 * validate input, pick labels and word results.
 */
import type { Verdict } from "../../../../components/VerdictCard";
import { day } from "../../../../lib/format";
import type { ApiError } from "../../../../lib/api";
import type { Deal, DealKind, Decision, EnforcementMode, EvaluateDealBody, MarginSnapshot, Me, Role } from "../../../../lib/types";
import { planName } from "../../_pulse/model";

/** UX spec F1: the live verdict waits this long after the last keystroke. */
export const DEBOUNCE_MS = 300;
/** Rule R3 / UX spec S3: an override reason needs at least this many characters (after trimming). */
export const MIN_REASON = 10;

/** The plan to suggest: the first one the customer is not already on. */
export function otherPlan(customer: MarginSnapshot, keys: string[]): string | null {
  return keys.find((k) => k !== customer.plan_key) ?? null;
}

// --- percent input ------------------------------------------------------------------------------------------

export type PercentCheck = { ok: true; value: number } | { ok: false; error: string };

/** Whole number 1–100 (UX spec F1 step 2). Anything else never reaches `/deals/evaluate`. */
export function parsePercent(raw: string): PercentCheck {
  const s = raw.trim();
  if (s === "") return { ok: false, error: "Enter a percent from 1 to 100." };
  if (!/^\d+$/.test(s)) return { ok: false, error: "Use a whole number from 1 to 100." };
  const value = Number(s);
  if (value < 1 || value > 100) return { ok: false, error: "Use a whole number from 1 to 100." };
  return { ok: true, value };
}

export const requestKey = (body: EvaluateDealBody) => JSON.stringify(body);

// --- verdict ------------------------------------------------------------------------------------------------

/** R1 decision + mode → verdict. In shadow mode a blocked change still goes through and is recorded. */
export function verdictOf(decision: Decision, mode: EnforcementMode | undefined): Exclude<Verdict, "idle" | "overridden"> {
  if (decision.allowed) return "allowed";
  return mode === "shadow" ? "would_block" : "blocked";
}

export const VERDICT_WORDS: Record<Verdict, string> = {
  allowed: "Allowed",
  blocked: "Blocked by margin floor",
  overridden: "Allowed with override",
  would_block: "Would be blocked (shadow mode)",
  idle: "Waiting for a valid request",
};

/** The submit button mirrors the verdict (UX spec S3). */
export function submitLabel(kind: DealKind, verdict: Verdict): string {
  if (kind === "reprice") return "Schedule change";
  return verdict === "blocked" ? "Request override" : "Apply discount";
}

export function submitHint(kind: DealKind, verdict: Verdict): string {
  if (verdict === "blocked") {
    return kind === "discount"
      ? "Sends the request to a finance admin. Nothing changes in Stripe until it is approved."
      : "Plan changes below the floor can't be overridden. Choose another plan or a smaller change.";
  }
  if (verdict === "would_block") return "Shadow mode: this goes through and is recorded for review.";
  if (verdict === "allowed") {
    return kind === "discount"
      ? "Creates a Stripe coupon on the subscription."
      : "Creates a Stripe subscription schedule for the next period.";
  }
  return "";
}

/**
 * The backend appends the default-cost note to the explanation (policy.evaluate). Split it off so the main
 * sentence and the note can be shown separately; both stay the backend's exact words.
 */
export function splitExplanation(explanation: string): { main: string; note: string | null } {
  // Aurva: "Not enough call history for …"; every other unit: "Not enough usage history for …".
  const at = explanation.search(/ Not enough (call|usage) history for /);
  if (at < 0) return { main: explanation, note: null };
  return { main: explanation.slice(0, at).trim(), note: explanation.slice(at).trim() };
}

// --- request wording ------------------------------------------------------------------------------------------

export const durationWords = (duration: "once" | "forever") => (duration === "forever" ? "every invoice" : "next invoice only");

/** `10% discount` / `plan change to Premium` — for sentences. */
export function whatText(deal: Pick<Deal, "params">): string {
  const p = deal.params;
  return "plan_key" in p ? `plan change to ${planName(p.plan_key)}` : `${p.percent_off}% discount`;
}

/** Ruling R-15: unix seconds → `Takes effect Jan 10 (next period). Customer notice due Dec 27.` */
export function datesLine(deal: Pick<Deal, "effective_at" | "notice_due_at">): string | null {
  if (deal.effective_at == null) return null;
  const takes = `Takes effect ${day(deal.effective_at)} (next period).`;
  return deal.notice_due_at == null ? takes : `${takes} Customer notice due ${day(deal.notice_due_at)}.`;
}

/**
 * Ruling R-16: `last_error` is Stripe's raw message. Show one short line without request ids; the full text stays
 * available as a tooltip.
 */
export function shortError(raw: string | null | undefined): string {
  if (!raw) return "Stripe didn't confirm the change.";
  let s = raw.replace(/^Request req_[A-Za-z0-9]+:\s*/, "").split("\n")[0].trim();
  if (s.length > 90) s = `${s.slice(0, 89).trimEnd()}…`;
  return `Stripe didn't apply it: ${s}`;
}

// --- roles (ruling R-41: a missing role is treated as deal desk, so approve stays disabled) ------------------

export const roleOf = (user: Me | null | undefined): Role => (user?.role === "finance_admin" ? "finance_admin" : "deal_desk");

export type Gate = { ok: true } | { ok: false; why: string };

const sameActor = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

/** UX spec F1 step 5: finance admins only, and never the person who asked. */
export function canApprove(deal: Deal, user: Me | null | undefined): Gate {
  if (roleOf(user) !== "finance_admin") return { ok: false, why: "Only finance admins can approve overrides." };
  const asked = [deal.requested_by, deal.decision?.override_requested_by];
  if (user && asked.some((who) => who && sameActor(user.email, who))) return { ok: false, why: "Another finance admin must approve this." };
  return { ok: true };
}

/** Ruling R-16: retrying an approved override needs a finance admin; other changes anyone signed in can retry. */
export function canRetry(deal: Deal, user: Me | null | undefined): Gate {
  if (deal.approver && roleOf(user) !== "finance_admin") {
    return { ok: false, why: "Only finance admins can retry an approved override." };
  }
  return { ok: true };
}

/** `applying` is the normal write-ahead state while Stripe answers; only after this long is a deal interrupted. */
export const STUCK_APPLYING_MS = 30_000;

/**
 * Retry is offered for a failed deal, and for one stuck in `applying` for over 30 s. The API sends no status
 * timestamp (`created_at` predates an override's approval), so `applyingSince` is when this page first saw the deal
 * applying, in ms; until then it is simply applying.
 */
export function canRetryStatus(deal: Deal, applyingSince: number | undefined, now: number): boolean {
  if (deal.status === "failed") return true;
  return deal.status === "applying" && applyingSince != null && now - applyingSince > STUCK_APPLYING_MS;
}

/**
 * `POST /deals/{id}/override-request` takes any signed-in user, whatever the role (backend `require_session`), so
 * both dashboard roles may send a blocked discount for approval; until the page knows who is signed in, it doesn't.
 */
export const canRequestOverride = (user: Me | null | undefined): boolean => user != null;

/** What a screen reader hears about the override reason once typing pauses (only the meaningful part). */
export function reasonProgress(n: number): string {
  if (n === 0) return "";
  if (n >= MIN_REASON) return "Reason is long enough.";
  const left = MIN_REASON - n;
  return `${left} more ${left === 1 ? "character" : "characters"} needed.`;
}

// --- outcomes (toasts) -----------------------------------------------------------------------------------------

export type Outcome = { kind: "success" | "info" | "error"; title: string; text: string; code?: string | null };

/** What a submitted, approved or retried deal did, in the UX spec §7 voice. */
export function outcomeOf(deal: Deal, customerName: string): Outcome {
  const code = deal.stripe_object_id;
  const what = whatText(deal);
  switch (deal.status) {
    case "applied":
      if ("plan_key" in deal.params) {
        const dates = datesLine(deal);
        return {
          kind: "success",
          title: "Plan change scheduled",
          text: `${customerName} moves to ${planName(deal.params.plan_key)}.${dates ? ` ${dates}` : ""}`,
          code,
        };
      }
      return {
        kind: "success",
        title: "Discount applied",
        text: `Coupon applied to ${customerName}'s ${deal.params.duration === "forever" ? "invoices from now on" : "next invoice"}`,
        code,
      };
    case "overridden":
      return {
        kind: "success",
        title: "Override approved",
        text: `${what} for ${customerName} · applies to the next invoice only`,
        code,
      };
    case "would_block":
      return {
        kind: "info",
        title: "Applied in shadow mode",
        text: `MarginPulse recorded that this ${what} would be blocked. Nothing was stopped.`,
        code,
      };
    case "override_pending":
      return { kind: "info", title: "Override requested", text: `A finance admin needs to approve the ${what} for ${customerName}.` };
    case "blocked":
      return { kind: "error", title: "Blocked by margin floor", text: deal.decision?.explanation ?? `The ${what} is below your floor.` };
    case "applying":
      return { kind: "info", title: "Applying…", text: "Stripe hasn't confirmed yet. Check the request history below." };
    case "failed":
      return { kind: "error", title: "Stripe rejected the change", text: shortError(deal.last_error) };
    default:
      return { kind: "info", title: "Request recorded", text: `${what} for ${customerName}.` };
  }
}

/** Toast copy for a failed call. The backend's own message (422/403/409/502) is always shown. */
export function failureOf(error: ApiError, action: string): Outcome {
  if (error.status === 502) {
    return {
      kind: "error",
      title: error.message || "Stripe rejected the change",
      text: "The request is saved as Failed in the history below, so it can be retried.",
    };
  }
  if (error.status === 0) return { kind: "error", title: `Couldn't ${action}`, text: "Can't reach MarginPulse. Check your connection and try again." };
  return { kind: "error", title: `Couldn't ${action}`, text: error.message };
}
