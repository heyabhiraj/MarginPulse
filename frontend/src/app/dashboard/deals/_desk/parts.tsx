"use client";

import { forwardRef, useEffect, useId, useRef, useState, type ReactNode } from "react";

import { Actor } from "../../../../components/Actor";
import { Dialog } from "../../../../components/Drawer";
import { Icon } from "../../../../components/Icon";
import { StatusPill } from "../../../../components/StatusPill";
import { clock, day, pct, timeTitle, usdPerUnit } from "../../../../lib/format";
import type { Deal, Me } from "../../../../lib/types";
import { MINUTES_VIEW, type UnitView } from "../../../../lib/units";
import { requestText } from "../../_pulse/model";
import {
  MIN_REASON,
  STUCK_APPLYING_MS,
  canApprove,
  canRequestOverride,
  canRetry,
  canRetryStatus,
  reasonProgress,
  shortError,
  type Gate,
} from "./model";

/** The reason's progress is spoken once typing has paused this long, never per keystroke (UX spec §8). */
const REASON_SETTLE_MS = 1000;

const shortUser = (email: string) => (email.includes("@") ? `${email.split("@")[0]}@` : email);
const customerOf = (deal: Deal) => deal.customer ?? "Unknown customer";

/** A gated action: stays focusable (aria-disabled) so the tooltip and the reason line can be reached. */
function gateProps(gate: Gate, gateId: string) {
  return gate.ok ? {} : { "aria-disabled": true as const, "aria-describedby": gateId, "data-tip": gate.why };
}

// --- pending approvals ----------------------------------------------------------------------------------

/** `$0.125/min`, `$0.012/1K tokens`: a price with what it covers. */
const priceText = (micros: number, view: UnitView) => `${usdPerUnit(micros, view.unit)}${view.suffix}`;

type PendingProps = {
  view?: UnitView;
  deals: Deal[] | undefined;
  user: Me | null;
  loading: boolean;
  /** Shown when the list could not be loaded at all. */
  errorText?: string | null;
  onApprove(deal: Deal, opener: HTMLButtonElement): void;
};

export const PendingApprovals = forwardRef<HTMLHeadingElement, PendingProps>(function PendingApprovals(
  { deals, user, loading, errorText, onApprove, view = MINUTES_VIEW },
  headingRef,
) {
  const list = deals ?? [];
  let body: ReactNode;
  if (loading) body = <p className="card-body muted">Loading requests…</p>;
  else if (errorText) body = <p className="card-body muted">{errorText}</p>;
  else if (!list.length) {
    body = <p className="card-body muted">No requests waiting. Blocked discounts sent for override show up here.</p>;
  } else {
    body = (
      <ul className="pend-list">
        {list.map((deal) => (
          <PendingItem key={deal.id} deal={deal} gate={canApprove(deal, user)} onApprove={onApprove} view={view} />
        ))}
      </ul>
    );
  }
  return (
    <section className="card" aria-labelledby="pend-title">
      <div className="card-head">
        <div>
          <h2 id="pend-title" ref={headingRef} tabIndex={-1}>
            Pending approvals
          </h2>
          <p>Finance admins approve overrides. Nobody can approve their own request.</p>
        </div>
        {list.length ? (
          <span className="pill neutral">
            <Icon name="clock" />
            {list.length} waiting
          </span>
        ) : null}
      </div>
      {body}
    </section>
  );
});

function PendingItem({ deal, gate, onApprove, view }: { deal: Deal; gate: Gate; onApprove: PendingProps["onApprove"]; view: UnitView }) {
  const gateId = useId();
  const d = deal.decision;
  return (
    <li>
      <div className="pend-main">
        <strong>{customerOf(deal)}</strong> · {requestText(deal)}
        <p className="pend-sub">
          <Actor deal={deal} />
          <span>
            ·{" "}
            <time dateTime={deal.created_at} title={timeTitle(deal.created_at)}>
              {day(deal.created_at)} {clock(deal.created_at)}
            </time>
          </span>
          {d ? (
            <span>
              · Blocked: {priceText(d.price_micros_per_min, view)} vs lowest {priceText(d.min_price_micros_per_min, view)}
            </span>
          ) : null}
        </p>
      </div>
      <div className="pend-actions">
        <button
          type="button"
          className="btn btn-primary btn-sm tip-left"
          {...gateProps(gate, gateId)}
          onClick={(e) => {
            if (gate.ok) onApprove(deal, e.currentTarget);
          }}
        >
          Approve once…
          <span className="sr-only">
            {" "}
            for {customerOf(deal)}, {requestText(deal)}
          </span>
        </button>
        {gate.ok ? null : (
          <p className="gate" id={gateId}>
            <Icon name="lock" />
            {gate.why}
          </p>
        )}
      </div>
    </li>
  );
}

// --- request history ------------------------------------------------------------------------------------

type HistoryProps = {
  deals: Deal[] | undefined;
  user: Me | null;
  loading: boolean;
  errorText?: string | null;
  /** Deal ids with an action in flight. */
  busy: ReadonlySet<string>;
  onRetry(deal: Deal): void;
  onRequestOverride(deal: Deal): void;
  onCreateQuote(deal: Deal): void;
};

/**
 * When this page first saw each deal in `applying` (ms). Re-renders as the next one passes STUCK_APPLYING_MS, so its
 * Retry appears on time even if no poll answers in between.
 */
function useApplyingSince(deals: Deal[]): ReadonlyMap<string, number> {
  const [since, setSince] = useState<ReadonlyMap<string, number>>(() => new Map());
  const applyingIds = deals
    .filter((d) => d.status === "applying")
    .map((d) => d.id)
    .join(" ");
  useEffect(() => {
    setSince((prev) => {
      const now = Date.now();
      const ids = applyingIds ? applyingIds.split(" ") : [];
      const next = new Map(ids.map((id) => [id, prev.get(id) ?? now] as const));
      const same = next.size === prev.size && ids.every((id) => prev.get(id) === next.get(id));
      return same ? prev : next;
    });
  }, [applyingIds]);

  // One timer for the next deal to turn stuck; each tick re-arms it for the one after.
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const now = Date.now();
    const waits = [...since.values()].map((t) => t + STUCK_APPLYING_MS - now).filter((ms) => ms >= 0);
    if (!waits.length) return;
    const timer = setTimeout(() => setTick((n) => n + 1), Math.min(...waits) + 1);
    return () => clearTimeout(timer);
  }, [since, tick]);
  return since;
}

export function RequestHistory({ deals, user, loading, errorText, busy, onRetry, onRequestOverride, onCreateQuote }: HistoryProps) {
  const list = deals ?? [];
  const applyingSince = useApplyingSince(list);
  const now = Date.now();
  let body: ReactNode;
  if (loading) body = <p className="card-body muted">Loading requests…</p>;
  else if (errorText) body = <p className="card-body muted">{errorText}</p>;
  else if (!list.length) {
    body = <p className="card-body muted">No requests yet. Check a discount or plan change above and send it.</p>;
  } else {
    body = (
      <div className="table-wrap">
        <table className="dt deal-hist">
          <caption className="sr-only">Request history</caption>
          <thead>
            <tr>
              <th scope="col">Time</th>
              <th scope="col">Customer</th>
              <th scope="col">Request</th>
              <th scope="col">Verdict</th>
              <th scope="col">By</th>
              <th scope="col">Stripe object</th>
            </tr>
          </thead>
          <tbody>
            {list.map((deal) => (
              <HistoryRow
                key={deal.id}
                deal={deal}
                retryable={canRetryStatus(deal, applyingSince.get(deal.id), now)}
                user={user}
                busy={busy.has(deal.id)}
                onRetry={onRetry}
                onRequestOverride={onRequestOverride}
                onCreateQuote={onCreateQuote}
              />
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  return (
    <section className="card" aria-labelledby="rh-title">
      <div className="card-head">
        <div>
          <h2 id="rh-title">Request history</h2>
          <p>Every request is checked against the floor and written to the audit trail.</p>
        </div>
      </div>
      {body}
    </section>
  );
}

function HistoryRow({
  deal,
  retryable,
  user,
  busy,
  onRetry,
  onRequestOverride,
  onCreateQuote,
}: {
  deal: Deal;
  /** Failed, or stuck in `applying` for over 30 s (I4): a deal applying right now shows only its pill. */
  retryable: boolean;
  user: Me | null;
  busy: boolean;
  onRetry(deal: Deal): void;
  onRequestOverride(deal: Deal): void;
  onCreateQuote(deal: Deal): void;
}) {
  const gateId = useId();
  const scheduled = deal.kind === "reprice" && deal.status === "applied" && deal.effective_at != null;
  const gate = canRetry(deal, user);
  const quotable = (user?.tenant?.features.quotes ?? false) && (deal.status === "applied" || deal.status === "overridden");
  const what = `${requestText(deal)} for ${customerOf(deal)}`;
  return (
    <tr>
      <td>
        <time dateTime={deal.created_at} title={timeTitle(deal.created_at)}>
          {day(deal.created_at)} · {clock(deal.created_at)}
        </time>
      </td>
      <th scope="row">{customerOf(deal)}</th>
      <td>{requestText(deal)}</td>
      <td className="hist-verdict">
        <StatusPill status={deal.status} label={scheduled ? `Scheduled ${day(deal.effective_at!)}` : undefined} />
        {scheduled && deal.notice_due_at != null ? (
          <span className="small muted"> notice due {day(deal.notice_due_at)}</span>
        ) : null}
        {retryable ? (
          <div className="hist-fix">
            <span className="small" title={deal.last_error ?? undefined}>
              {deal.status === "failed" ? shortError(deal.last_error) : "Interrupted before Stripe confirmed."}
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-sm tip-left"
              {...gateProps(gate, gateId)}
              aria-disabled={!gate.ok || busy || undefined}
              onClick={() => {
                if (gate.ok && !busy) onRetry(deal);
              }}
            >
              <Icon name="refresh" />
              {busy ? "Retrying…" : "Retry"}
              <span className="sr-only"> {what}</span>
            </button>
            {gate.ok ? null : (
              <span className="gate" id={gateId}>
                <Icon name="lock" />
                {gate.why}
              </span>
            )}
          </div>
        ) : null}
        {deal.status === "blocked" && deal.kind === "discount" && canRequestOverride(user) ? (
          <div className="hist-fix">
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              aria-disabled={busy || undefined}
              onClick={() => {
                if (!busy) onRequestOverride(deal);
              }}
            >
              Request override
              <span className="sr-only"> {what}</span>
            </button>
          </div>
        ) : null}
      </td>
      <td>
        <Actor deal={deal} />
        {deal.approver ? (
          <span className="small muted" title={deal.override_reason ?? undefined}>
            {" "}
            · approved by {shortUser(deal.approver)}
          </span>
        ) : null}
      </td>
      <td>
        {deal.stripe_object_id ? <code>{deal.stripe_object_id}</code> : <span className="muted">—</span>}
        {quotable && deal.quote_pdf_url ? (
          <div className="hist-fix">
            <a href={deal.quote_pdf_url} target="_blank" rel="noopener noreferrer">
              Quote PDF ↗<span className="sr-only"> for {customerOf(deal)}</span>
            </a>
          </div>
        ) : null}
        {quotable && !deal.quote_pdf_url ? (
          <div className="hist-fix">
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              aria-disabled={busy || undefined}
              onClick={() => {
                if (!busy) onCreateQuote(deal);
              }}
            >
              {busy ? "Creating quote…" : "Create quote"}
              <span className="sr-only"> {what}</span>
            </button>
          </div>
        ) : null}
      </td>
    </tr>
  );
}

// --- approve dialog -------------------------------------------------------------------------------------

type ApproveDialogProps = {
  view?: UnitView;
  deal: Deal | null;
  busy: boolean;
  /** Message from the backend (403/422/409), shown under the reason. */
  error: string | null;
  onCancel(): void;
  onApprove(reason: string): void;
  returnFocus(): HTMLElement | null | undefined;
};

/** UX spec S3 override dialog: reason ≥ 10 characters with a counter, one consequence line, Approve once / Cancel. */
export function ApproveDialog({ deal, busy, error, onCancel, onApprove, returnFocus, view = MINUTES_VIEW }: ApproveDialogProps) {
  const [reason, setReason] = useState("");
  const area = useRef<HTMLTextAreaElement>(null);
  const ids = useId();
  const helpId = `${ids}-help`;
  const countId = `${ids}-count`;
  const errId = `${ids}-err`;
  const n = reason.trim().length;
  const ok = n >= MIN_REASON;
  const d = deal?.decision;
  // The visible counter follows every keystroke; screen readers get its meaning once typing pauses.
  const [spoken, setSpoken] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setSpoken(reasonProgress(n)), REASON_SETTLE_MS);
    return () => clearTimeout(timer);
  }, [n]);

  const submit = () => {
    if (!ok) {
      area.current?.focus();
      return;
    }
    if (!busy) onApprove(reason.trim());
  };

  return (
    <Dialog
      open={deal != null}
      onClose={onCancel}
      title={deal ? `Approve override for ${customerOf(deal)}` : ""}
      returnFocus={returnFocus}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onCancel}>
            Cancel
          </button>
          <button
            type="button"
            className={`btn btn-primary${busy ? " is-loading" : ""}`}
            aria-disabled={!ok || busy || undefined}
            aria-describedby={ok ? undefined : helpId}
            onClick={submit}
          >
            {busy ? <Icon name="spinner" spin /> : null}
            Approve once
          </button>
        </>
      }
    >
      {deal ? (
        <>
          <p className="small muted">
            {requestText(deal)} · requested by {deal.requested_by} at {clock(deal.created_at)}
          </p>
          {d ? (
            <div className="strip crit">
              <Icon name="ban" />
              <p>
                Blocked: would charge <strong className="num">{priceText(d.price_micros_per_min, view)}</strong> against a
                lowest price of <strong className="num">{priceText(d.min_price_micros_per_min, view)}</strong> (margin{" "}
                {pct(d.margin_bps_after)}).
              </p>
            </div>
          ) : null}
          <div className="strip info">
            <Icon name="info" />
            <p>Applies to the next invoice only, then expires.</p>
          </div>
          <div className="field approve-field">
            <label htmlFor={`${ids}-reason`}>
              Reason <span className="muted">(required)</span>
            </label>
            <textarea
              ref={area}
              id={`${ids}-reason`}
              className="input"
              rows={3}
              value={reason}
              aria-required="true"
              aria-invalid={error ? true : undefined}
              aria-describedby={`${helpId} ${countId}${error ? ` ${errId}` : ""}`}
              onChange={(e) => setReason(e.target.value)}
            />
            <div className="field-foot">
              <span className="help" id={helpId}>
                At least {MIN_REASON} characters. Your auditor reads this.
              </span>
              <span className={`counter${ok ? " ok" : ""}`} id={countId}>
                {n} / {MIN_REASON}
              </span>
              <span className="sr-only" aria-live="polite">
                {spoken}
              </span>
            </div>
            <p className="field-err" id={errId} role="alert">
              {error ? (
                <>
                  <Icon name="alert" />
                  {error}
                </>
              ) : null}
            </p>
          </div>
        </>
      ) : null}
    </Dialog>
  );
}
