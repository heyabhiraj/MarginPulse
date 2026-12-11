/**
 * Pure helpers for S5 Audit (UX spec §5 S5): readable sentences for each recorded action, day grouping, and the
 * tamper-evident chain badge (ruling R-9). Event shapes come from the backend's `record_audit` call sites.
 */
import { isAgentActor } from "../../../../components/Actor";
import { statusLabel } from "../../../../components/StatusPill";
import { dayYear, int, signedInt, usd } from "../../../../lib/format";
import type { AuditEvent, AuditKind, AuditVerify, ChainReport } from "../../../../lib/types";

export const FILTERS: { key: AuditKind | "all"; label: string }[] = [
  { key: "all", label: "All" },
  { key: "decisions", label: "Decisions" },
  { key: "invoices", label: "Invoices" },
  { key: "calls", label: "Calls" },
  { key: "settings", label: "Settings" },
];

/** Same prefixes as backend/app/routers/audit.py KIND_PREFIXES. */
export function categoryOf(action: string): string {
  if (action.startsWith("deal.")) return "Decisions";
  if (action.startsWith("invoice.")) return "Invoices";
  if (/^(calls|meter|demo)\./.test(action)) return "Calls";
  if (/^(policy|checkout|customer)\./.test(action)) return "Settings";
  return "Other";
}

type Details = Record<string, unknown>;
const str = (v: unknown) => (typeof v === "string" && v ? v : null);
const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const obj = (v: unknown): Details => (v && typeof v === "object" && !Array.isArray(v) ? (v as Details) : {});
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const plural = (n: number, one: string, many: string) => `${int(n)} ${n === 1 ? one : many}`;
const shortId = (id: string) => (id.length > 12 ? `${id.slice(0, 9)}…` : id);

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

/** One plain sentence per recorded action; unknown actions fall back to the action code and subject. */
export function describeEvent(e: AuditEvent): string {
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
    case "invoice.held": {
      const gap = num(diff.delta_minutes);
      if (gap) return `Held invoice ${inv} — minutes differ by ${signedInt(gap)}`;
      const reason = str(diff.reason);
      return reason ? `Held invoice ${inv} — ${reason}` : `Held invoice ${inv}`;
    }
    case "invoice.verified":
      return `Verified invoice ${inv} — minutes and amount match the call ledger`;
    case "invoice.verifying":
      return `Verifying invoice ${inv} against the call ledger`;
    case "invoice.waiting": {
      const n = num(diff.pending_batches);
      return n ? `Invoice ${inv} is waiting for usage (${plural(n, "call batch", "call batches")} on the way)` : `Invoice ${inv} is waiting for usage`;
    }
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
      return `Shadow check for invoice ${inv}: matches the call ledger`;
    case "invoice.shadow_mismatch": {
      const gap = num(diff.delta_minutes);
      return `Shadow check for invoice ${inv}: mismatch${gap ? ` (${signedInt(gap)} min)` : ""} — charged anyway`;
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
    case "meter.batch_dead": {
      const minutes = num(d.value);
      const attempts = num(d.attempts);
      return `A usage batch${minutes != null ? ` of ${int(minutes)} min` : ""} couldn't be delivered to Stripe${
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

export function matches(e: AuditEvent, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return `${describeEvent(e)} ${e.actor} ${e.action} ${e.subject_id} ${JSON.stringify(e.details ?? {})}`.toLowerCase().includes(q);
}

// --- chain badge (R-9) --------------------------------------------------------------------------------------

export type ChainBadge =
  | { state: "verified"; text: string }
  | { state: "broken"; text: string; reason: string; auditRecord: number | null };

const CHAIN_NAMES = { audit: "Audit trail", calls: "Call ledger" } as const;

/**
 * `Chain verified · {n} records` (calls + audit records), or the first broken chain — the audit trail first, since its
 * record numbers are the ones listed on this page. `broken_at_id: null` means records are missing.
 */
export function chainBadge(v: AuditVerify): ChainBadge {
  if (v.audit.ok && v.calls.ok) return { state: "verified", text: `Chain verified · ${int(v.calls.length + v.audit.length)} records` };
  const [name, report]: [keyof typeof CHAIN_NAMES, ChainReport] = !v.audit.ok ? ["audit", v.audit] : ["calls", v.calls];
  const text = report.broken_at_id != null ? `Chain broken at record #${report.broken_at_id}` : "Chain broken: records missing";
  const reason = `${CHAIN_NAMES[name]}: ${report.reason ?? "the chain doesn't verify"}`;
  return { state: "broken", text, reason, auditRecord: name === "audit" ? report.broken_at_id : null };
}
