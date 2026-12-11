/**
 * Pure helpers for S5 Audit (UX spec §5 S5): readable sentences for each recorded action, day grouping, and the
 * tamper-evident chain badge (ruling R-9). Event shapes come from the backend's `record_audit` call sites.
 */
import { isAgentActor } from "../../../../components/Actor";
import { statusLabel } from "../../../../components/StatusPill";
import { dayYear, int, signedInt, usd } from "../../../../lib/format";
import type { AuditEvent, AuditKind, AuditVerify, ChainReport } from "../../../../lib/types";
import { MINUTES_VIEW, quantity, type UnitView } from "../../../../lib/units";

/** The `calls` kind (call records, usage events, meter, demo) reads "Usage" for every unit but Aurva's minutes. */
const usageLabel = (view: UnitView) => (view.unit === "minutes" ? "Calls" : "Usage");

export const FILTERS: { key: AuditKind | "all"; label: string }[] = [
  { key: "all", label: "All" },
  { key: "decisions", label: "Decisions" },
  { key: "invoices", label: "Invoices" },
  { key: "calls", label: "Calls" },
  { key: "settings", label: "Settings" },
];

/** The filter chips in the company's words. */
export const filtersFor = (view: UnitView = MINUTES_VIEW) =>
  FILTERS.map((f) => (f.key === "calls" ? { ...f, label: usageLabel(view) } : f));

/** Same prefixes as backend/app/routers/audit.py KIND_PREFIXES (a test parses that file to keep them in step). */
const KIND_PREFIXES: [string, (view: UnitView) => string][] = [
  ["deal.", () => "Decisions"],
  ["invoice.", () => "Invoices"],
  ...["calls.", "usage.", "meter.", "demo."].map((p): [string, (view: UnitView) => string] => [p, usageLabel]),
  ...["policy.", "checkout.", "customer.", "tenant.", "team.", "stripe.", "plan."].map(
    (p): [string, (view: UnitView) => string] => [p, () => "Settings"],
  ),
];

export function categoryOf(action: string, view: UnitView = MINUTES_VIEW): string {
  const hit = KIND_PREFIXES.find(([prefix]) => action.startsWith(prefix));
  return hit ? hit[1](view) : "Other";
}

type Details = Record<string, unknown>;
const str = (v: unknown) => (typeof v === "string" && v ? v : null);
const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const obj = (v: unknown): Details => (v && typeof v === "object" && !Array.isArray(v) ? (v as Details) : {});
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const plural = (n: number, one: string, many: string) => `${int(n)} ${n === 1 ? one : many}`;
const shortId = (id: string) => (id.length > 12 ? `${id.slice(0, 9)}…` : id);
const ROLE_WORDS: Record<string, string> = { finance_admin: "Finance admin", deal_desk: "Deal desk" };
/** Aurva's invoices are checked against the call ledger, every other unit's against the usage ledger. */
const ledgerOf = (view: UnitView) => (view.unit === "minutes" ? "call" : "usage");
/** `20 min` for Aurva (as today), `2,000 tokens` otherwise. */
const amountOf = (n: number, view: UnitView) => quantity(n, view);

/** The kind the timeline shows: MCP acts as `actor_kind: "api"`, `actor: "agent:mcp"` — that is the AI agent. */
export function actorKindOf(e: AuditEvent): AuditEvent["actor_kind"] {
  return isAgentActor(e.actor_kind, e.actor) ? "agent" : e.actor_kind;
}

/** Short actor for sentences: `finance@`, `AI agent`, `API key ops`, `Stripe`, `System`. */
export function whoOf(e: AuditEvent): string {
  if (actorKindOf(e) === "agent") return "AI agent";
  if (e.actor_kind === "user") return e.actor.includes("@") ? `${e.actor.split("@")[0]}@` : e.actor;
  if (e.actor_kind === "api") return e.actor.startsWith("api:") ? `API key ${e.actor.slice(4)}` : e.actor;
  if (e.actor === "stripe") return "Stripe";
  if (e.actor === "system") return "System";
  return cap(e.actor.replace(/[-_]+/g, " "));
}

/** Full actor for the meta line and details. */
export function actorLong(e: AuditEvent): string {
  if (actorKindOf(e) === "agent") return `AI agent (MCP) · ${e.actor}`;
  return e.actor_kind === "user" ? e.actor : whoOf(e);
}

function requestOf(d: Details): string {
  const params = obj(d.params);
  if (d.kind === "discount") {
    const pctOff = num(params.percent_off);
    const how = params.duration === "forever" ? "every invoice" : "next invoice";
    return pctOff != null ? `a ${pctOff}% discount (${how})` : "a discount";
  }
  if (d.kind === "reprice") {
    const plan = str(params.plan_key);
    return plan ? `a plan change to ${cap(plan)}` : "a plan change";
  }
  return "a deal";
}

/**
 * One plain sentence per recorded action, in the company's unit (`view`: Aurva's minutes and call ledger, or e.g.
 * tokens and the usage ledger); unknown actions fall back to the action code and subject.
 */
export function describeEvent(e: AuditEvent, view: UnitView = MINUTES_VIEW): string {
  const d = e.details ?? {};
  const who = whoOf(e);
  const inv = shortId(e.subject_id);
  const diff = obj(d.diff);
  switch (e.action) {
    case "deal.blocked":
      return `${who} requested ${requestOf(d)} — Blocked (R1)`;
    case "deal.would_block":
      return `${who} requested ${requestOf(d)} — would be blocked (shadow mode), applied anyway`;
    case "deal.applied":
      return d.kind === "reprice" ? `${who} scheduled ${requestOf(d)}` : `${who} applied ${requestOf(d)}`;
    case "deal.override_requested":
      return `${who} requested an override for ${requestOf(d)}`;
    case "deal.overridden":
      return `${who} approved an override for ${requestOf(d)}`;
    case "deal.failed":
      return `Stripe didn't apply ${requestOf(d)}`;
    case "deal.retried":
      return `${who} retried ${requestOf(d)}`;
    case "deal.quote_created": {
      const quote = str(d.stripe_quote_id);
      return `${who} created a Stripe quote${quote ? ` (${quote})` : ""}`;
    }
    case "invoice.held": {
      const gap = num(diff.delta_minutes);
      if (gap) return `Held invoice ${inv} — ${view.plural} differ by ${signedInt(gap)}`;
      const reason = str(diff.reason);
      return reason ? `Held invoice ${inv} — ${reason}` : `Held invoice ${inv}`;
    }
    case "invoice.verified":
      return `Verified invoice ${inv} — ${view.plural} and amount match the ${ledgerOf(view)} ledger`;
    case "invoice.verifying":
      return `Verifying invoice ${inv} against the ${ledgerOf(view)} ledger`;
    case "invoice.waiting": {
      const n = num(diff.pending_batches);
      const batch = `${ledgerOf(view)} batch`;
      return n ? `Invoice ${inv} is waiting for usage (${plural(n, batch, `${batch}es`)} on the way)` : `Invoice ${inv} is waiting for usage`;
    }
    case "invoice.sent": {
      const due = num(d.due_date);
      return `Sent invoice ${inv} to the customer${due != null ? `, due ${dayYear(due)}` : ""}`;
    }
    case "invoice.footer_failed":
      return `Stripe didn't take the verification footer on invoice ${inv}`;
    case "invoice.released": {
      const reason = str(d.reason);
      return `${who} released invoice ${inv} without changes${reason ? ` — “${reason}”` : ""}`;
    }
    case "invoice.paid": {
      const card = str(d.card_last4);
      return `Invoice ${inv} paid${card ? ` with card ···${card}` : ""}`;
    }
    case "invoice.payment_failed":
      return `Payment failed for invoice ${inv}`;
    case "invoice.not_checked":
      return `Invoice ${inv} not checked — no usage to verify`;
    case "invoice.shadow_match":
      return `Shadow check for invoice ${inv}: matches the ${ledgerOf(view)} ledger`;
    case "invoice.shadow_mismatch": {
      const gap = num(diff.delta_minutes);
      const words = view.unit === "minutes" ? "min" : Math.abs(gap ?? 0) === 1 ? view.singular : view.plural;
      return `Shadow check for invoice ${inv}: mismatch${gap ? ` (${signedInt(gap)} ${words})` : ""} — charged anyway`;
    }
    case "invoice.corrected": {
      const cents = num(d.amount_cents);
      return `${who} applied a ${cents != null ? `${usd(Math.abs(cents))} ` : ""}correction to invoice ${inv}`;
    }
    case "invoice.charged_unverified":
      return `Stripe charged invoice ${inv} outside MarginPulse before it was verified`;
    case "invoice.finalize_failed":
      return `Stripe couldn't finalize invoice ${inv}`;
    case "calls.ingested": {
      const accepted = num(d.accepted) ?? 0;
      const extra = [
        num(d.duplicate) ? plural(num(d.duplicate)!, "duplicate", "duplicates") : null,
        num(d.rejected) ? `${int(num(d.rejected)!)} rejected` : null,
      ].filter(Boolean);
      return `${who} sent ${plural(accepted, "call record", "call records")}${extra.length ? ` (${extra.join(", ")})` : ""}`;
    }
    case "usage.ingested": {
      const accepted = num(d.accepted) ?? 0;
      const extra = [
        num(d.duplicate) ? plural(num(d.duplicate)!, "duplicate", "duplicates") : null,
        num(d.rejected) ? `${int(num(d.rejected)!)} rejected` : null,
      ].filter(Boolean);
      return `${who} sent ${plural(accepted, "usage event", "usage events")}${extra.length ? ` (${extra.join(", ")})` : ""}`;
    }
    case "usage.alert_set": {
      const at = num(d.threshold_units);
      return `${who} set a usage alert${at != null ? ` at ${amountOf(at, view)}` : ""} for ${e.subject_id}`;
    }
    case "usage.alert_removed":
      return `${who} removed the usage alert for ${e.subject_id}`;
    case "usage.alert_triggered": {
      const at = num(d.threshold_units);
      return `Usage alert for ${e.subject_id}${at != null ? `: crossed ${amountOf(at, view)}` : " triggered"}`;
    }
    case "usage.cancelled_at_source": {
      const units = num(d.units);
      const ident = str(d.identifier);
      return `${who} cancelled ${units != null ? amountOf(units, view) : "usage"} at Stripe${ident ? ` (${ident})` : ""}`;
    }
    case "meter.batch_dead": {
      const minutes = num(d.value);
      const attempts = num(d.attempts);
      return `A usage batch${minutes != null ? ` of ${amountOf(minutes, view)}` : ""} couldn't be delivered to Stripe${
        attempts != null ? ` after ${plural(attempts, "attempt", "attempts")}` : ""
      }`;
    }
    case "demo.injected_duplicate": {
      const minutes = num(d.minutes);
      return `${who} sent ${minutes != null ? `${int(minutes)} ` : ""}duplicate minutes to Stripe (demo)`;
    }
    case "demo.clock_advanced": {
      const to = num(d.advanced_to);
      return `${who} advanced the Stripe test clock${to != null ? ` to ${dayYear(to)}` : ""}`;
    }
    case "policy.mode_changed": {
      const from = str(d.from);
      const to = str(d.to);
      return from && to ? `${who} switched enforcement from ${cap(from)} to ${cap(to)}` : `${who} changed the enforcement mode`;
    }
    case "checkout.link_created": {
      const name = str(d.name);
      return `${who} created a Checkout link${name ? ` for ${name}` : ""}`;
    }
    case "customer.onboarded": {
      const ref = str(d.external_ref);
      const plan = str(d.plan_key);
      return `Customer ${ref ?? e.subject_id} subscribed through Checkout${plan ? ` (${cap(plan)} plan)` : ""}`;
    }
    case "customer.imported": {
      const plan = str(d.plan_key);
      return `${who} imported a customer from Stripe${plan ? ` (${cap(plan)} plan)` : ""}`;
    }
    case "customer.added": {
      const ref = str(d.external_ref);
      const plan = str(d.plan_key);
      return `${who} added customer ${ref ?? e.subject_id}${plan ? ` on the ${cap(plan)} plan` : ""}`;
    }
    case "customer.portal_link_created":
      return `${who} created a Stripe customer portal link for ${e.subject_id}`;
    case "plan.created": {
      const plan = str(d.plan_key) ?? e.subject_id;
      return `${who} created the ${cap(plan)} plan`;
    }
    case "plan.updated": {
      const plan = str(d.plan_key) ?? e.subject_id;
      const version = num(d.version);
      return `${who} updated the ${cap(plan)} plan${version != null ? ` (version ${version})` : ""}`;
    }
    case "tenant.registered": {
      const company = str(d.company_name);
      return `${who} created the ${company ? `${company} ` : ""}workspace`;
    }
    case "team.member_added": {
      const email = str(d.email) ?? e.subject_id;
      const role = str(d.role);
      return `${who} added ${email} to the team${role ? ` as ${ROLE_WORDS[role] ?? role}` : ""}`;
    }
    case "stripe.connected": {
      const account = str(d.account_name) ?? str(d.account_id);
      return `${who} connected Stripe${account ? ` (${account})` : ""}`;
    }
    case "stripe.disconnected":
      return `${who} disconnected Stripe`;
    case "stripe.event_skipped": {
      const what = str(d.type) ?? str(d.event_id) ?? e.subject_id;
      const attempts = num(d.attempts);
      return `MarginPulse skipped Stripe event ${what}${attempts != null ? ` after ${plural(attempts, "attempt", "attempts")}` : ""}`;
    }
    default: {
      if (e.action.startsWith("invoice.")) return `Invoice ${inv}: ${statusLabel(e.action.slice(8))}`;
      return `${e.action} · ${e.subject_type} ${e.subject_id}`;
    }
  }
}

/** `details` as label/value rows for the expanded event; nested objects are flattened (`params percent off`). */
export function detailRows(details: Details, prefix = ""): [string, string][] {
  const rows: [string, string][] = [];
  for (const [key, value] of Object.entries(details ?? {})) {
    const label = `${prefix}${key.replace(/_/g, " ")}`;
    if (value && typeof value === "object" && !Array.isArray(value)) rows.push(...detailRows(value as Details, `${label} `));
    else if (value == null) rows.push([label, "—"]);
    else if (typeof value === "boolean") rows.push([label, value ? "yes" : "no"]);
    else if (Array.isArray(value)) rows.push([label, value.map(String).join(", ")]);
    else rows.push([label, String(value)]);
  }
  return rows;
}

/** Events grouped by local day, newest first, keeping the API's order inside a day. */
export function groupByDay(events: AuditEvent[], now: Date): { label: string; items: AuditEvent[] }[] {
  const today = dayYear(now);
  const groups: { key: string; label: string; items: AuditEvent[] }[] = [];
  for (const e of events) {
    const key = dayYear(e.created_at);
    let g = groups.find((x) => x.key === key);
    if (!g) {
      g = { key, label: key === today ? `Today · ${key}` : key, items: [] };
      groups.push(g);
    }
    g.items.push(e);
  }
  return groups;
}

export function matches(e: AuditEvent, query: string, view: UnitView = MINUTES_VIEW): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return `${describeEvent(e, view)} ${e.actor} ${e.action} ${e.subject_id} ${JSON.stringify(e.details ?? {})}`.toLowerCase().includes(q);
}

// --- chain badge (R-9) --------------------------------------------------------------------------------------

export type ChainBadge =
  | { state: "verified"; text: string }
  | { state: "broken"; text: string; reason: string; auditRecord: number | null };

const CHAIN_NAMES = { audit: "Audit trail", calls: "Call ledger" } as const;
const chainName = (name: keyof typeof CHAIN_NAMES, view: UnitView) =>
  name === "calls" && view.unit !== "minutes" ? "Usage ledger" : CHAIN_NAMES[name];

/**
 * `Chain verified · {n} records` (calls + audit records), or the first broken chain — the audit trail first, since its
 * record numbers are the ones listed on this page. `broken_at_id: null` means records are missing.
 */
export function chainBadge(v: AuditVerify, view: UnitView = MINUTES_VIEW): ChainBadge {
  if (v.audit.ok && v.calls.ok) return { state: "verified", text: `Chain verified · ${int(v.calls.length + v.audit.length)} records` };
  const [name, report]: [keyof typeof CHAIN_NAMES, ChainReport] = !v.audit.ok ? ["audit", v.audit] : ["calls", v.calls];
  const text = report.broken_at_id != null ? `Chain broken at record #${report.broken_at_id}` : "Chain broken: records missing";
  const reason = `${chainName(name, view)}: ${report.reason ?? "the chain doesn't verify"}`;
  return { state: "broken", text, reason, auditRecord: name === "audit" ? report.broken_at_id : null };
}
