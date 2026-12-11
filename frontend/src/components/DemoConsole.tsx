"use client";

import Link from "next/link";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { CancelAtSource, hasCancelOffer } from "./CancelAtSource";
import { CheckoutLinkForm } from "./CheckoutLinkForm";
import { Icon } from "./Icon";
import { useToast } from "./Toast";
import {
  demoAdvanceClock,
  demoInjectDuplicate,
  demoProgress,
  demoSimulate,
  demoStripeSync,
  getMarginCustomers,
  toApiError,
} from "../lib/api";
import { dayYear, int } from "../lib/format";
import { togglePresenting, usePresenting } from "../lib/present";
import type { DemoProgress, DemoStripeSyncRow } from "../lib/types";
import { RETRY_MS } from "../lib/usePoll";
import { isFinanceAdmin, useCurrentUser } from "../lib/useCurrentUser";

/** Progress is polled this often while the month streams (and not at all otherwise). */
export const PROGRESS_POLL_MS = 1000;
/** Step 3 of the demo script: duplicate minutes that bypass the call ledger. */
const INJECT_MINUTES = 20;
/** The demo customer step 3 targets, by its reference (Bluefin Health in the seeded demo world). */
const BLUEFIN_REF = "cc_bluefin";
/** Step 5 onboards Harbor Telecare (UK) live. */
const NEW_CUSTOMER = { name: "Harbor Telecare", country: "GB", externalRef: "cc_harbor" };

const ADVANCE_HINT = "Disabled until step 2 shows a ✓ for every customer.";
/** After a new injection the earlier check is void: Stripe's totals only match again once it counts the duplicate. */
const RECHECK_HINT = "Check Stripe again first: it can take up to a minute to count the duplicate minutes.";

type Action = "stream" | "check" | "inject" | "advance";
/** Step 3's outcome: sent by this console just now, or found already in Stripe's window (e.g. after a reload). */
type Injection = { name: string; minutes: number; earlier: boolean };

/** Bluefin's injected minutes as the backend counts them (R-53), when there are any. */
function injectionIn(rows: DemoStripeSyncRow[] | null | undefined): Injection | null {
  const row = rows?.find((r) => r.external_ref === BLUEFIN_REF);
  return row && row.injected_minutes > 0 ? { name: row.name, minutes: row.injected_minutes, earlier: true } : null;
}

// --- pieces -----------------------------------------------------------------------------------------------

function DemoStep({
  n,
  title,
  note,
  state,
  button,
  children,
}: {
  n: number;
  title: string;
  note?: ReactNode;
  state?: "done" | "running";
  button: ReactNode;
  children?: ReactNode;
}) {
  return (
    <li className={`dstep${state ? ` ${state}` : ""}`}>
      <span className="dnum" aria-hidden="true">
        {state === "done" ? <Icon name="check" /> : n}
      </span>
      <div className="dmain">
        <div className="drow">
          <div>
            <h3>
              {n}. {title}
            </h3>
            {note ? <p className="dnote">{note}</p> : null}
          </div>
          {button}
        </div>
        {children}
      </div>
    </li>
  );
}

/** The visible label stays short ("Advance"); the accessible name adds the step ("Advance — Advance clock…"). */
function StepButton({
  label,
  step,
  disabled,
  reasonId,
  loading,
  done,
  onClick,
}: {
  label: string;
  step: string;
  disabled: boolean;
  reasonId?: string;
  loading?: boolean;
  done?: boolean;
  onClick(): void;
}) {
  return (
    <button
      type="button"
      className={`btn btn-secondary btn-sm${loading ? " is-loading" : ""}`}
      aria-label={`${label} — ${step}`}
      aria-disabled={disabled || undefined}
      aria-describedby={disabled ? reasonId : undefined}
      onClick={() => {
        if (!disabled) onClick();
      }}
    >
      {loading ? <Icon name="spinner" spin /> : done ? <Icon name="check" /> : null}
      {label}
    </button>
  );
}

function Reason({ id, children }: { id: string; children: ReactNode }) {
  return (
    <p className="dreason" id={id}>
      <Icon name="info" />
      {children}
    </p>
  );
}

function ErrorLine({ children }: { children: ReactNode }) {
  return (
    <p className="dres derr" role="alert">
      <Icon name="alert" />
      {children}
    </p>
  );
}

/** The backend's verdict (`ok`) decides the row; injected minutes are explained, never inferred here (R-53). */
function RowStatus({ row }: { row: DemoStripeSyncRow }) {
  const injected = row.injected_minutes;
  if (row.ok && injected > 0) {
    return (
      <span className="injected">
        <Icon name="alert" />
        {`+${int(injected)} injected`}
        <span className="dsub">{`Stripe ${int(row.stripe_minutes)} = ledger ${int(row.ledger_minutes)} + ${int(injected)} injected`}</span>
      </span>
    );
  }
  if (row.ok) {
    return (
      <span className="ok">
        <Icon name="check" />
        Match
      </span>
    );
  }
  return (
    <span className="wait">
      <Icon name="clock" />
      Waiting
      {row.pending_minutes > 0 ? <span className="dsub">{`${int(row.pending_minutes)} min on the way`}</span> : null}
      {injected > 0 ? (
        <span className="dsub">{`Stripe should show ${int(row.ledger_minutes + injected)} (ledger + ${int(injected)} injected)`}</span>
      ) : null}
    </span>
  );
}

// --- console ----------------------------------------------------------------------------------------------

/**
 * S7 — Demo console (dev builds, finance admins): drives the live demo in order. 1 stream a month of calls →
 * 2 check Stripe has every minute → 3 inject 20 duplicate minutes on Bluefin → 4 advance the Stripe test clock
 * (only once every customer matches) → 5 onboard a new customer through Checkout. Every number comes from the API.
 * `onClose` hides the panel (AppShell): "Open Invoices" calls it so the console never covers the invoice it points to.
 */
export function DemoConsole({ onClose }: { onClose?(): void } = {}) {
  const toast = useToast();
  const ids = useId();
  const present = usePresenting();
  const user = useCurrentUser();
  const canCancel = isFinanceAdmin(user) && Boolean(user?.tenant?.features?.cancel_at_source);

  const [busy, setBusy] = useState<Action | null>(null);
  const [progress, setProgress] = useState<DemoProgress | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [pollTick, setPollTick] = useState(0);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [rows, setRows] = useState<DemoStripeSyncRow[] | null>(null);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [injection, setInjection] = useState<Injection | null>(null);
  const [injectError, setInjectError] = useState<string | null>(null);
  const [advancedTo, setAdvancedTo] = useState<number | null>(null);
  const [advanceError, setAdvanceError] = useState<string | null>(null);

  // Where the simulation stands when the console opens (it may already be running or done).
  useEffect(() => {
    let live = true;
    demoProgress()
      .then((p) => {
        if (live) setProgress(p);
      })
      .catch((err) => {
        if (live) setPollError(toApiError(err).message);
      });
    return () => {
      live = false;
    };
  }, []);

  // Poll every second while the month streams; back off to RETRY_MS after a failed poll.
  const pollFailed = useRef(false);
  useEffect(() => {
    if (!progress?.running) return;
    let live = true;
    const timer = setTimeout(
      async () => {
        try {
          const next = await demoProgress();
          if (!live) return;
          pollFailed.current = false;
          setPollError(null);
          setProgress(next);
        } catch (err) {
          if (!live) return;
          pollFailed.current = true;
          setPollError(toApiError(err).message);
          setPollTick((t) => t + 1);
        }
      },
      pollFailed.current ? RETRY_MS : PROGRESS_POLL_MS,
    );
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [progress, pollTick]);

  // Announce the end of a stream this console watched.
  const wasRunning = useRef(false);
  useEffect(() => {
    if (!progress) return;
    if (wasRunning.current && !progress.running && !progress.error) {
      toast.show({
        title: "A month of calls is in",
        body: `${int(progress.calls_done)} calls streamed. Next: check Stripe has every minute.`,
      });
    }
    wasRunning.current = progress.running;
  }, [progress, toast]);

  const running = Boolean(progress?.running);
  const total = progress?.calls_total ?? 0;
  const done = progress?.calls_done ?? 0;
  const streamDone = Boolean(progress) && !running && total > 0 && done >= total;
  // Also true after a backend restart (progress is in memory) once Stripe sync shows ledger minutes.
  const streamed = streamDone || Boolean(rows?.some((r) => r.ledger_minutes > 0));
  const percent = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  // Advance follows the backend's verdict alone: it already accounts for the minutes step 3 injected.
  const allClear = rows != null && rows.length > 0 && rows.every((r) => r.ok);
  const anyInjected = Boolean(rows?.some((r) => r.ok && r.injected_minutes > 0));
  // Step 3 is done once this console injected, or once the backend reports Bluefin's injected minutes.
  const injected = injection ?? injectionIn(rows);

  async function stream() {
    if (running || busy) return;
    setBusy("stream");
    setStreamError(null);
    // A new month: the previous check, injection and clock no longer apply.
    setRows(null);
    setCheckError(null);
    setInjection(null);
    setInjectError(null);
    setAdvancedTo(null);
    setAdvanceError(null);
    try {
      setProgress(await demoSimulate());
    } catch (err) {
      const error = toApiError(err);
      if (error.status === 409) {
        // Already running (another tab or the rehearsal script): follow it.
        try {
          setProgress(await demoProgress());
        } catch {
          setStreamError(error.message);
        }
      } else {
        setStreamError(error.message);
      }
    } finally {
      setBusy(null);
    }
  }

  async function check() {
    if (running || busy) return;
    setBusy("check");
    setCheckError(null);
    try {
      setRows((await demoStripeSync()).customers);
    } catch (err) {
      setCheckError(toApiError(err).message);
    } finally {
      setBusy(null);
    }
  }

  async function inject() {
    if (!streamed || running || busy || injected) return;
    setBusy("inject");
    setInjectError(null);
    try {
      // Ask the backend too: after a reload this page doesn't remember an earlier injection, Stripe's window does.
      const [{ customers }, sync] = await Promise.all([getMarginCustomers(), demoStripeSync()]);
      const target = customers.find((c) => c.external_ref === BLUEFIN_REF);
      if (!target) {
        setInjectError(`No customer with the reference ${BLUEFIN_REF} in this workspace. Reset the demo (make demo-reset).`);
        return;
      }
      const earlier = injectionIn(sync.customers);
      if (earlier) {
        setInjection(earlier);
        return;
      }
      const result = await demoInjectDuplicate(target.end_customer_id, INJECT_MINUTES);
      setInjection({ name: target.name, minutes: result.minutes, earlier: false });
      // The last check predates the duplicate: Advance needs a fresh one (ok again once Stripe == ledger + injected).
      setRows(null);
      setCheckError(null);
      toast.show({
        kind: "info",
        title: `Injected ${int(result.minutes)} duplicate minutes`,
        body: `Stripe gets ${int(result.minutes)} extra minutes for ${target.name} with no call record behind them.`,
      });
    } catch (err) {
      setInjectError(toApiError(err).message);
    } finally {
      setBusy(null);
    }
  }

  const canAdvance = allClear && !running && advancedTo == null;
  async function advance() {
    if (!canAdvance || busy) return;
    setBusy("advance");
    setAdvanceError(null);
    try {
      const { advanced_to } = await demoAdvanceClock();
      setAdvancedTo(advanced_to);
      toast.show({
        title: "Clock advanced",
        body: `Stripe's test clock is at ${dayYear(advanced_to)}. Renewal invoices are on their way to Invoices.`,
      });
    } catch (err) {
      setAdvanceError(toApiError(err).message);
    } finally {
      setBusy(null);
    }
  }

  // --- step 1 ---
  const streamTitle = "Stream a month of calls";
  const streamLabel = running ? "Streaming…" : busy === "stream" ? "Starting…" : streamDone ? "Run again" : "Start";
  // --- step 2 ---
  const checkTitle = "Check Stripe has every minute";
  const checkLabel = busy === "check" ? "Checking…" : rows ? "Check again" : "Check";
  const checkReasonId = `${ids}-check-why`;
  // --- step 3 ---
  const injectTitle = `Inject ${INJECT_MINUTES} duplicate minutes`;
  const injectReasonId = `${ids}-inject-why`;
  const injectBlocked = !streamed || running;
  // --- step 4 ---
  const advanceTitle = "Advance clock to period end";
  const advanceReasonId = `${ids}-advance-why`;

  let checkSummary: string | null = null;
  if (rows) {
    if (!rows.length) checkSummary = "No demo customers found. Reset the demo (make demo-reset).";
    else if (allClear && anyInjected)
      checkSummary = "Stripe has every ledger minute, plus the injected duplicates. You can advance the clock.";
    else if (allClear) checkSummary = "Stripe has every minute. You can advance the clock.";
    else checkSummary = "Some minutes haven't reached Stripe yet. Check again in a few seconds.";
  }

  return (
    <>
      <ol className="dsteps">
        <DemoStep
          n={1}
          title={streamTitle}
          note={
            <>
              Sends call records through <code>POST /api/v1/calls</code>.
            </>
          }
          state={running ? "running" : streamDone ? "done" : undefined}
          button={
            <StepButton
              label={streamLabel}
              step={streamTitle}
              disabled={running || busy != null}
              loading={running || busy === "stream"}
              onClick={stream}
            />
          }
        >
          {running || total > 0 ? (
            <>
              <div
                className="progress"
                role="progressbar"
                aria-label="Calls streamed"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={percent}
              >
                <span style={{ width: `${percent}%` }} />
              </div>
              <p className="dres num">{`${int(done)} / ${int(total)} calls`}</p>
            </>
          ) : null}
          {progress?.error ? <ErrorLine>{progress.error}</ErrorLine> : null}
          {streamError ? <ErrorLine>{streamError}</ErrorLine> : null}
          {pollError ? <ErrorLine>{`Can't read progress: ${pollError}`}</ErrorLine> : null}
        </DemoStep>

        <DemoStep
          n={2}
          title={checkTitle}
          note="Compares Stripe meter totals with the call ledger."
          state={busy === "check" ? "running" : allClear ? "done" : undefined}
          button={
            <StepButton
              label={checkLabel}
              step={checkTitle}
              disabled={running || busy != null}
              reasonId={checkReasonId}
              loading={busy === "check"}
              onClick={check}
            />
          }
        >
          {running ? <Reason id={checkReasonId}>Wait for the stream to finish.</Reason> : null}
          {rows?.length ? (
            <div className="table-wrap dsync">
              <table className="dt">
                <caption className="sr-only">Stripe meter totals vs call ledger</caption>
                <thead>
                  <tr>
                    <th scope="col">Customer</th>
                    <th scope="col" className="r">
                      Ledger
                    </th>
                    <th scope="col" className="r">
                      Stripe
                    </th>
                    <th scope="col">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.external_ref}>
                      <th scope="row">{row.name}</th>
                      <td className="r num">{int(row.ledger_minutes)}</td>
                      <td className="r num">{int(row.stripe_minutes)}</td>
                      <td>
                        <RowStatus row={row} />
                        {canCancel && hasCancelOffer(row) ? (
                          <CancelAtSource
                            offer={row}
                            endCustomerId={
                              row.end_customer_id ??
                              (async () => (await getMarginCustomers()).customers.find((c) => c.external_ref === row.external_ref)?.end_customer_id)
                            }
                            onDone={() => void check()}
                          />
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          {checkSummary ? <p className="dres">{checkSummary}</p> : null}
          {checkError ? <ErrorLine>{checkError}</ErrorLine> : null}
        </DemoStep>

        <DemoStep
          n={3}
          title={injectTitle}
          note="Bluefin Health only; bypasses the call ledger."
          state={injected ? "done" : busy === "inject" ? "running" : undefined}
          button={
            <StepButton
              label={busy === "inject" ? "Injecting…" : injected ? "Injected" : "Inject"}
              step={injectTitle}
              disabled={injectBlocked || busy != null || injected != null}
              reasonId={injectReasonId}
              loading={busy === "inject"}
              done={injected != null}
              onClick={inject}
            />
          }
        >
          {injectBlocked && !injected ? (
            <Reason id={injectReasonId}>{running ? "Wait for the stream to finish." : "Stream calls first."}</Reason>
          ) : null}
          {injected ? (
            <p className="dres">
              {injected.earlier
                ? `Injected ${int(injected.minutes)} duplicate minutes for ${injected.name} this billing period.`
                : `Sent ${int(injected.minutes)} duplicate minutes to Stripe for ${injected.name} (no ledger record). Stripe counts them within about a minute; check again to see them.`}
            </p>
          ) : null}
          {injectError ? <ErrorLine>{injectError}</ErrorLine> : null}
        </DemoStep>

        <DemoStep
          n={4}
          title={advanceTitle}
          note="Moves the Stripe test clock past the period end, so Stripe drafts the renewal invoices."
          state={advancedTo != null ? "done" : busy === "advance" ? "running" : undefined}
          button={
            <StepButton
              label={busy === "advance" ? "Advancing…" : advancedTo != null ? "Advanced" : "Advance"}
              step={advanceTitle}
              disabled={!canAdvance || busy != null}
              reasonId={advanceReasonId}
              loading={busy === "advance"}
              done={advancedTo != null}
              onClick={advance}
            />
          }
        >
          {advancedTo == null && !allClear ? (
            <Reason id={advanceReasonId}>{injection && !injection.earlier ? RECHECK_HINT : ADVANCE_HINT}</Reason>
          ) : null}
          {advancedTo != null ? (
            <p className="dres">
              {`Clock at ${dayYear(advancedTo)} · `}
              <Link href="/dashboard/invoices" onClick={() => onClose?.()}>
                Open Invoices
              </Link>
            </p>
          ) : null}
          {advanceError ? <ErrorLine>{advanceError}</ErrorLine> : null}
          <p className="dnote drunbook">
            {"If an invoice stays 'Verifying', a webhook was missed — run "}
            <code>{"stripe events resend <id>"}</code>
            {" or reset the demo."}
          </p>
        </DemoStep>

        <DemoStep
          n={5}
          title="New customer via Checkout"
          note="Creates a Stripe Checkout link; pay with the test card 4242 4242 4242 4242."
          button={null}
        >
          <CheckoutLinkForm defaults={NEW_CUSTOMER} compact />
        </DemoStep>
      </ol>

      <div className="demo-extras">
        <h3>Presenting</h3>
        <p className="dnote">Larger type for a projector. Shortcut: press P.</p>
        <div className="extras">
          <button type="button" className="btn btn-secondary btn-sm" aria-pressed={present} onClick={togglePresenting}>
            <Icon name="present" />
            Presenting mode
          </button>
        </div>
      </div>
    </>
  );
}
