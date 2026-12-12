"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Icon } from "./Icon";
import { demoProgress, demoSimulate, toApiError } from "../lib/api";

/** Where the "seen the tour" flag lives (per browser). */
export const TOUR_KEY = "mp-tour-v1";

/** True when the dev-only demo console answers for this user (finance admin of the demo workspace). */
export function useDemoAvailable(): boolean {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    let cancelled = false;
    demoProgress()
      .then(() => !cancelled && setAvailable(true))
      .catch(() => !cancelled && setAvailable(false));
    return () => {
      cancelled = true;
    };
  }, []);
  return available;
}

export type SampleState =
  | { status: "idle" }
  | { status: "running"; done: number; total: number }
  | { status: "done" }
  | { status: "error"; message: string };

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** One click: simulate a month of calls, then follow the progress until it finishes. */
export function useSampleData(onDone?: () => void): { state: SampleState; start(): Promise<void> } {
  const [state, setState] = useState<SampleState>({ status: "idle" });
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const start = useCallback(async () => {
    setState({ status: "running", done: 0, total: 0 });
    try {
      let progress;
      try {
        progress = await demoSimulate();
      } catch (err) {
        if (toApiError(err).status !== 409) throw err; // 409: already running, so just follow it
        progress = await demoProgress();
      }
      while (alive.current && progress.running) {
        if (progress.error) throw new Error(progress.error);
        setState({ status: "running", done: progress.calls_done, total: progress.calls_total });
        await sleep(1500);
        progress = await demoProgress();
      }
      if (progress.error) throw new Error(progress.error);
      if (!alive.current) return;
      setState({ status: "done" });
      onDone?.();
    } catch (err) {
      if (alive.current) setState({ status: "error", message: err instanceof Error ? err.message : "Couldn't load sample data." });
    }
  }, [onDone]);

  return { state, start };
}

/** The "Load sample data" button with its own progress text. */
export function SampleDataButton({ onDone, className = "btn btn-primary" }: { onDone?: () => void; className?: string }) {
  const { state, start } = useSampleData(onDone);
  const running = state.status === "running";
  return (
    <span className="sample-data">
      <button type="button" className={className} disabled={running} onClick={() => void start()}>
        <Icon name="zap" />
        {running ? "Loading sample data…" : state.status === "done" ? "Load it again" : "Load sample data"}
      </button>
      {running ? (
        <span className="small muted" role="status">
          {state.total > 0 ? `Sending calls ${state.done} of ${state.total}` : "Starting…"}
        </span>
      ) : null}
      {state.status === "done" ? (
        <span className="small muted" role="status">
          Done. Your numbers appear in a few seconds.
        </span>
      ) : null}
      {state.status === "error" ? (
        <span className="small field-err" role="alert">
          {state.message}
        </span>
      ) : null}
    </span>
  );
}

type Step = { id: string; title: string; body: string };
const STEPS: Step[] = [
  { id: "data", title: "1. Load sample data", body: "One click fills the workspace with a month of calls for three fictional customers, sent to your Stripe sandbox." },
  { id: "margin", title: "2. See who is losing money", body: "Margin Pulse shows each customer's margin against your floor, worst first. Anyone under the floor is flagged." },
  { id: "deals", title: "3. Check a discount", body: "In Deal Desk, ask for a discount. If it would sell below cost plus the floor, it is blocked until a second finance admin approves." },
  { id: "invoices", title: "4. Catch a wrong invoice", body: "Open the Demo console (top right): add duplicate usage, then advance the clock. The renewal invoice is held and shows the difference." },
];

/** First-time guided tour: a small card, bottom right. Skippable, and re-openable from the account menu. */
export function Walkthrough({ onClose, onOpenDemo }: { onClose(): void; onOpenDemo(): void }) {
  const [step, setStep] = useState(0);
  const current = STEPS[step];
  const last = step === STEPS.length - 1;
  const [loaded, setLoaded] = useState(false);

  function finish() {
    try {
      window.localStorage.setItem(TOUR_KEY, "done");
    } catch {
      /* private mode: the tour just shows again next time */
    }
    onClose();
  }

  return (
    <aside className="tour" role="dialog" aria-label="Guided walkthrough" aria-live="polite">
      <div className="tour-head">
        <span className="tour-kicker">QUICK TOUR · {step + 1} OF {STEPS.length}</span>
        <button type="button" className="icon-btn sm" aria-label="Close tour" onClick={finish}>
          <Icon name="x" />
        </button>
      </div>
      <h2>{current.title}</h2>
      <p>{current.body}</p>
      <div className="tour-action">
        {current.id === "data" ? (
          <SampleDataButton
            onDone={() => {
              setLoaded(true);
              setStep(1);
            }}
          />
        ) : null}
        {current.id === "margin" ? (
          <Link className="btn btn-secondary" href="/dashboard">
            Show Margin Pulse
          </Link>
        ) : null}
        {current.id === "deals" ? (
          <Link className="btn btn-secondary" href="/dashboard/deals">
            Open Deal Desk
          </Link>
        ) : null}
        {current.id === "invoices" ? (
          <>
            <button type="button" className="btn btn-secondary" onClick={onOpenDemo}>
              Open Demo console
            </button>
            <Link className="btn btn-secondary" href="/dashboard/invoices">
              Open Invoices
            </Link>
          </>
        ) : null}
      </div>
      <div className="tour-nav">
        <span className="tour-dots" aria-hidden="true">
          {STEPS.map((s, i) => (
            <i key={s.id} className={i === step ? "on" : i < step ? "past" : ""} />
          ))}
        </span>
        <span>
          {step > 0 ? (
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setStep(step - 1)}>
              Back
            </button>
          ) : null}
          {last ? (
            <button type="button" className="btn btn-primary btn-sm" onClick={finish}>
              Finish
            </button>
          ) : (
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setStep(step + 1)}>
              {step === 0 && !loaded ? "Skip" : "Next"}
            </button>
          )}
        </span>
      </div>
    </aside>
  );
}
