"use client";

import { useId, useRef, useState } from "react";

import { Dialog, Drawer } from "../../../../components/Drawer";
import { Icon } from "../../../../components/Icon";
import { StatusPill, statusLabel } from "../../../../components/StatusPill";
import { Stepper } from "../../../../components/Stepper";
import { useToast } from "../../../../components/Toast";
import { correctInvoice, recheckInvoice, releaseInvoice, toApiError } from "../../../../lib/api";
import { int, usd } from "../../../../lib/format";
import type { Invoice, Me } from "../../../../lib/types";
import { MINUTES_VIEW, type UnitView } from "../../../../lib/units";
import {
  NOT_CHECKED_TIP,
  canRecheck,
  causeSentence,
  correctGate,
  correctionOf,
  customerOf,
  diffRows,
  hostedUrlOf,
  isChargedOutside,
  isMismatch,
  minuteGap,
  periodOf,
  releaseGate,
  ledgerWord,
  releaseReasonOf,
  sentLine,
  shortId,
  statusLabelOf,
  stepsOf,
  type Gate,
} from "./model";

const MIN_REASON = 10;

/** Status pill with the card for paid invoices, the Checkout tooltip for "Not checked", and ···last4 after a shadow charge. */
export function InvoiceStatus({ inv, tip = true }: { inv: Invoice; tip?: boolean }) {
  const pill = <StatusPill status={inv.status} label={statusLabelOf(inv)} />;
  if (inv.status === "not_checked" && tip) {
    return (
      <span className="tip-left" data-tip={NOT_CHECKED_TIP} tabIndex={0}>
        {pill}
      </span>
    );
  }
  const shadowCharged = (inv.status === "shadow_match" || inv.status === "shadow_mismatch") && inv.card_last4;
  return (
    <>
      {pill}
      {shadowCharged ? <span className="after-pill">···{inv.card_last4}</span> : null}
    </>
  );
}

/** A gated action stays focusable (aria-disabled) so its tooltip and reason line can be reached (as on S3). */
function gateProps(gate: Gate, gateId: string) {
  return gate.ok ? {} : { "aria-disabled": true as const, "aria-describedby": gateId, "data-tip": gate.why };
}

type DrawerProps = {
  /** The company's unit (default minutes). */
  view?: UnitView;
  inv: Invoice;
  user: Me | null;
  onClose(): void;
  /** Where focus goes when the drawer closes (the invoking row, looked up fresh). */
  returnFocus(): HTMLElement | null | undefined;
  /** An action's response, shown straight away (the list poll catches up). */
  onUpdated(inv: Invoice): void;
  announce(text: string): void;
};

/** S4 verification drawer: stepper, Stripe-vs-ledger diff, plain cause, and the finance-admin actions (F3). */
export function InvoiceDrawer({ view = MINUTES_VIEW, inv, user, onClose, returnFocus, onUpdated, announce }: DrawerProps) {
  const toast = useToast();
  const ids = useId();
  const releaseBtn = useRef<HTMLButtonElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const [busy, setBusy] = useState<"correct" | "recheck" | "release" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [releasing, setReleasing] = useState(false);
  const [releaseError, setReleaseError] = useState<string | null>(null);

  const who = customerOf(inv);
  const held = inv.status === "held";
  const correction = correctionOf(inv, view);
  const cGate = correctGate(user);
  const rGate = releaseGate(user);
  const cause = held || inv.status === "shadow_mismatch" ? causeSentence(inv, view) : null;
  const diff = inv.diff_json ?? {};
  const rows = diffRows(inv, view);
  const releaseReason = releaseReasonOf(inv);
  const total = inv.invoice_total_cents != null ? usd(inv.invoice_total_cents) : null;

  const correct = async () => {
    if (!cGate.ok || busy || !correction) return;
    setBusy("correct");
    setError(null);
    try {
      const next = await correctInvoice(inv.stripe_invoice_id);
      onUpdated(next);
      toast.show({
        title: "Correction applied",
        body: `Correction line added to ${who}'s draft invoice. Status: ${statusLabelOf(next) ?? statusLabel(next.status)}.`,
      });
    } catch (e) {
      setError(`Couldn't apply the correction: ${toApiError(e).message}`);
    } finally {
      setBusy(null);
    }
  };

  const recheck = async () => {
    if (busy) return;
    setBusy("recheck");
    setError(null);
    try {
      const next = await recheckInvoice(inv.stripe_invoice_id);
      onUpdated(next);
      const gap = next.status === "held" && isMismatch(next) ? minuteGap(next) : null;
      const text = gap
        ? `Rechecked just now — still ${int(Math.abs(gap))} ${view.plural} apart.`
        : next.status === inv.status
          ? `Rechecked just now — still ${statusLabel(next.status).toLowerCase()}.`
          : `Rechecked just now — now ${statusLabelOf(next) ?? statusLabel(next.status)}.`;
      setNote(text);
      announce(text);
    } catch (e) {
      setError(`Couldn't recheck: ${toApiError(e).message}`);
    } finally {
      setBusy(null);
    }
  };

  const release = async (reason: string) => {
    if (!rGate.ok || busy) return;
    setBusy("release");
    setReleaseError(null);
    try {
      const next = await releaseInvoice(inv.stripe_invoice_id, reason);
      setReleasing(false);
      onUpdated(next);
      toast.show({
        kind: "info",
        title: "Invoice released",
        body: isChargedOutside(inv)
          ? `Stripe had already charged ${who}; your reason is on the audit trail.`
          : `${who} is charged${total ? ` ${total}` : ""} as Stripe drafted it.`,
      });
    } catch (e) {
      setReleaseError(toApiError(e).message);
    } finally {
      setBusy(null);
    }
  };

  /** After a release the button is gone, so focus lands on the drawer's close button instead. */
  const releaseReturn = () =>
    releaseBtn.current?.isConnected
      ? releaseBtn.current
      : body.current?.closest(".drawer")?.querySelector<HTMLElement>(".drawer-head button");

  const period = periodOf(inv);
  const gateLines: { id: string; gate: Gate }[] = [
    ...(correction ? [{ id: `${ids}-cgate`, gate: cGate }] : []),
    { id: `${ids}-rgate`, gate: rGate },
  ];

  const footer = held ? (
    <>
      {correction ? (
        <button
          type="button"
          className={`btn btn-primary${busy === "correct" ? " is-loading" : ""}`}
          {...gateProps(cGate, `${ids}-cgate`)}
          aria-busy={busy === "correct" || undefined}
          onClick={correct}
        >
          {busy === "correct" ? <Icon name="spinner" spin /> : null}
          {correction.label}
        </button>
      ) : null}
      <button
        ref={releaseBtn}
        type="button"
        className="btn btn-secondary"
        {...gateProps(rGate, `${ids}-rgate`)}
        aria-haspopup="dialog"
        onClick={() => {
          if (!rGate.ok || busy) return;
          setReleaseError(null);
          setReleasing(true);
        }}
      >
        Release without changes
      </button>
      <RecheckButton busy={busy === "recheck"} onClick={recheck} />
      {gateLines.map(({ id, gate }) =>
        gate.ok ? null : (
          <p className="gate-foot" id={id} key={id}>
            <Icon name="lock" />
            {gate.why}
          </p>
        ),
      )}
      <p className="field-err inv-err" role="alert">
        {error ? (
          <>
            <Icon name="alert" />
            {error}
          </>
        ) : null}
      </p>
    </>
  ) : (
    <>
      {canRecheck(inv) ? <RecheckButton busy={busy === "recheck"} onClick={recheck} /> : null}
      <button type="button" className="btn btn-ghost" onClick={onClose}>
        Close
      </button>
      <p className="field-err inv-err" role="alert">
        {error ? (
          <>
            <Icon name="alert" />
            {error}
          </>
        ) : null}
      </p>
    </>
  );

  return (
    <Drawer
      open
      onClose={onClose}
      returnFocus={returnFocus}
      closeLabel="Close verification detail"
      title={
        <>
          {who} · <span className="mono inv-title-id">{shortId(inv.stripe_invoice_id)}</span>
        </>
      }
      subtitle={inv.status === "not_checked" ? "Not a usage invoice" : (period ?? undefined)}
      meta={<InvoiceStatus inv={inv} tip={false} />}
      footer={footer}
    >
      <div ref={body} className="inv-drawer">
        {held ? (
          <div className="strip crit inv-hold">
            <Icon name="pause" />
            <p>Nothing is charged until this invoice matches your {ledgerWord(view)} ledger.</p>
          </div>
        ) : null}
        {inv.status === "sent" ? (
          <p className="sent-note">
            <Icon name="mail" />
            <span>{sentLine(inv)}</span>
            {hostedUrlOf(inv) ? (
              <a href={hostedUrlOf(inv)!} target="_blank" rel="noopener noreferrer">
                Hosted invoice ↗
              </a>
            ) : null}
          </p>
        ) : null}
        <Stepper steps={stepsOf(inv, view)} label="Verification steps" />
        {rows ? (
          <>
            <h3>{view.unit === "minutes" ? "Stripe draft vs call ledger" : "Stripe draft vs usage ledger"}</h3>
            <div className="table-wrap">
              <table className="dt diff-table">
                <caption className="sr-only">Stripe draft compared with the {view.unit === "minutes" ? "call" : "usage"} ledger</caption>
                <thead>
                  <tr>
                    <th scope="col">Line</th>
                    <th scope="col" className="r">
                      Stripe
                    </th>
                    <th scope="col" className="r">
                      Ledger
                    </th>
                    <th scope="col" className="r">
                      Difference
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.label} className={row.total ? "diff-row-total" : undefined}>
                      <th scope="row">{row.label}</th>
                      <td className="r num">{row.stripe}</td>
                      <td className="r num">{row.ledger}</td>
                      <td className={`r num ${row.diff ? "diff-pos" : "muted"}`}>{row.diff ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {total ? <p className="footnote">Invoice total in Stripe: {total}</p> : null}
          </>
        ) : inv.status === "not_checked" ? (
          <p className="sub">This invoice has no usage line, so there is nothing to verify against the {ledgerWord(view)} ledger.</p>
        ) : null}
        {cause ? (
          <div className="strip crit cause">
            <Icon name="alert" />
            <div className="cause-text">
              <p>{cause}</p>
              {isChargedOutside(inv) && diff.stripe_status ? <p className="small">Stripe status: {diff.stripe_status}</p> : null}
            </div>
          </div>
        ) : null}
        {diff.stripe_payment_failed ? (
          <div className="strip warn cause">
            <Icon name="xCircle" />
            <p>Stripe reported a failed payment attempt.</p>
          </div>
        ) : null}
        {diff.last_error ? (
          <div className="strip warn cause">
            <Icon name="alert" />
            <p>
              Stripe didn&apos;t finalize or charge it: {diff.last_error}. The invoice is still held at Stripe; the next
              check retries.
            </p>
          </div>
        ) : null}
        {!isChargedOutside(inv) && diff.stripe_status ? <p className="footnote">Stripe status: {diff.stripe_status}</p> : null}
        {inv.footer_text || inv.footer_preview ? (
          <>
            <h3>Invoice footer</h3>
            <p className="footnote">{inv.footer_text ? "Written to the invoice" : "Will be written when it charges"}</p>
            <p className="inv-footer-text">{inv.footer_text || inv.footer_preview}</p>
          </>
        ) : null}
        {note ? <p className="footnote">{note}</p> : null}
        {correction ? <p className="footnote">{correction.footnote}</p> : null}
        {inv.correction_cents ? (
          <p className="footnote inv-done">
            <Icon name="check" />
            Correction line on this invoice: {usd(inv.correction_cents)}.
          </p>
        ) : null}
        {releaseReason ? <p className="footnote">Released without changes: “{releaseReason}”</p> : null}
      </div>
      <ReleaseDialog
        open={releasing}
        inv={inv}
        view={view}
        busy={busy === "release"}
        error={releaseError}
        onCancel={() => setReleasing(false)}
        onRelease={release}
        returnFocus={releaseReturn}
      />
    </Drawer>
  );
}

function RecheckButton({ busy, onClick }: { busy: boolean; onClick(): void }) {
  return (
    <button type="button" className={`btn btn-ghost${busy ? " is-loading" : ""}`} aria-busy={busy || undefined} onClick={onClick}>
      <Icon name={busy ? "spinner" : "refresh"} spin={busy} />
      {busy ? "Rechecking…" : "Recheck"}
    </button>
  );
}

type ReleaseProps = {
  open: boolean;
  inv: Invoice;
  view: UnitView;
  busy: boolean;
  error: string | null;
  onCancel(): void;
  onRelease(reason: string): void;
  returnFocus(): HTMLElement | null | undefined;
};

/** "Release without changes" (F3): a reason of at least 10 characters, opened over the drawer (R-45). */
function ReleaseDialog({ open, inv, view, busy, error, onCancel, onRelease, returnFocus }: ReleaseProps) {
  const [reason, setReason] = useState("");
  const area = useRef<HTMLTextAreaElement>(null);
  const ids = useId();
  const n = reason.trim().length;
  const ok = n >= MIN_REASON;
  const total = inv.invoice_total_cents != null ? usd(inv.invoice_total_cents) : null;
  // Stripe already charged it (R-21): releasing charges nothing, it records the reason and marks the invoice paid.
  const charged = isChargedOutside(inv);

  const submit = () => {
    if (!ok) {
      area.current?.focus();
      return;
    }
    if (!busy) onRelease(reason.trim());
  };
  // While the release is in flight, Escape, Cancel and the backdrop do nothing: the answer (or its error) lands
  // in this dialog, with the reason still there to send again.
  const cancel = () => {
    if (busy) return;
    setReason("");
    onCancel();
  };

  return (
    <Dialog
      open={open}
      alert
      onClose={cancel}
      title={`Release ${customerOf(inv)}'s invoice without changes?`}
      returnFocus={returnFocus}
      footer={
        <>
          <button type="button" className="btn btn-ghost" aria-disabled={busy || undefined} onClick={cancel}>
            Cancel
          </button>
          <button
            type="button"
            className={`btn btn-danger${busy ? " is-loading" : ""}`}
            aria-disabled={!ok || busy || undefined}
            aria-describedby={ok ? undefined : `${ids}-help`}
            onClick={submit}
          >
            {busy ? <Icon name="spinner" spin /> : null}
            {charged ? "Release and mark paid" : total ? `Release and charge ${total}` : "Release and charge"}
          </button>
        </>
      }
    >
      <div className="strip warn">
        <Icon name="alert" />
        {charged ? (
          <p>Stripe already charged this invoice; releasing records your reason and marks it paid.</p>
        ) : (
          <p>
            Charges {total ? <strong className="num">{total}</strong> : "the invoice"} as Stripe drafted it, without
            matching your {ledgerWord(view)} ledger.
          </p>
        )}
      </div>
      <div className="field release-field">
        <label htmlFor={`${ids}-reason`}>
          Reason for releasing <span className="muted">(required)</span>
        </label>
        <textarea
          ref={area}
          id={`${ids}-reason`}
          className="input"
          rows={3}
          value={reason}
          aria-required="true"
          aria-invalid={error ? true : undefined}
          aria-describedby={`${ids}-help ${ids}-count${error ? ` ${ids}-err` : ""}`}
          onChange={(e) => setReason(e.target.value)}
        />
        <div className="field-foot">
          <span className="help" id={`${ids}-help`}>
            At least {MIN_REASON} characters. Your auditor reads this.
          </span>
          <span className={`counter${ok ? " ok" : ""}`} id={`${ids}-count`}>
            {n} / {MIN_REASON}
          </span>
        </div>
        <p className="field-err" id={`${ids}-err`} role="alert">
          {error ? (
            <>
              <Icon name="alert" />
              {error}
            </>
          ) : null}
        </p>
      </div>
    </Dialog>
  );
}
