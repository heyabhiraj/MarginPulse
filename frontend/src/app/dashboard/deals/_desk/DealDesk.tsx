"use client";

import Link from "next/link";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import "./deals.css";
import { ROLE_LABELS } from "../../../../components/AppShell";
import { EmptyState } from "../../../../components/EmptyState";
import { Icon } from "../../../../components/Icon";
import { MathCard } from "../../../../components/MathCard";
import { SegmentedControl, type SegmentOption } from "../../../../components/SegmentedControl";
import { useToast } from "../../../../components/Toast";
import { VerdictCard, type Verdict } from "../../../../components/VerdictCard";
import {
  approveOverride,
  createQuote,
  evaluateDeal,
  getMarginCustomers,
  getPlans,
  listDeals,
  requestOverride,
  retryDeal,
  submitDeal,
  toApiError,
  type ApiError,
} from "../../../../lib/api";
import { int, pct, pctCompact } from "../../../../lib/format";
import { feeLine, tierLine } from "../../../../lib/plans";
import { shortUnit, unitFromSpec, type UnitView } from "../../../../lib/units";
import type {
  Deal,
  DealKind,
  Decision,
  DiscountDuration,
  EvaluateDealBody,
  MarginList,
  MarginSnapshot,
  Me,
  Plan,
} from "../../../../lib/types";
import { useCurrentUser } from "../../../../lib/useCurrentUser";
import { RETRY_MS, usePoll } from "../../../../lib/usePoll";
import { planName } from "../../_pulse/model";
import {
  DEBOUNCE_MS,
  VERDICT_WORDS,
  datesLine,
  durationWords,
  failureOf,
  otherPlan,
  outcomeOf,
  parsePercent,
  requestKey,
  splitExplanation,
  submitHint,
  submitLabel,
  verdictOf,
  type Outcome,
} from "./model";
import { ApproveDialog, PendingApprovals, RequestHistory } from "./parts";

/** Pending approvals must reach the second finance admin quickly; the customer list changes slowly. */
const DEALS_POLL_MS = 3000;
const MARGIN_POLL_MS = 5000;
/** Plans change rarely (R-48: `GET /plans`). */
const PLANS_POLL_MS = 60_000;

// --- hooks ------------------------------------------------------------------------------------------------

/** `value` once it has stopped changing for `ms`. */
function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

type Evaluation = { key: string; body: EvaluateDealBody; decision?: Decision; error?: ApiError };

/**
 * Live verdict (UX spec F1 step 3): `POST /deals/evaluate` 300 ms after the request last changed. Invalid input
 * (`body` null) is never sent. Only the newest request's answer is kept, so a slow response can't overwrite a
 * newer one.
 */
function useLiveEvaluation(body: EvaluateDealBody | null) {
  const key = body ? requestKey(body) : null;
  const [evaluation, setEvaluation] = useState<Evaluation | null>(null);
  const latest = useRef<string | null>(null); // newest request sent
  const shown = useRef<string | null>(null); // request whose answer is in `evaluation`

  const run = useCallback(async (k: string) => {
    const requestBody = JSON.parse(k) as EvaluateDealBody;
    latest.current = k;
    let next: Evaluation;
    try {
      next = { key: k, body: requestBody, decision: await evaluateDeal(requestBody) };
    } catch (error) {
      next = { key: k, body: requestBody, error: toApiError(error) };
    }
    if (latest.current !== k) return;
    shown.current = k;
    setEvaluation(next);
  }, []);

  useEffect(() => {
    if (!key) {
      latest.current = null;
      return;
    }
    if (shown.current === key) {
      latest.current = key; // back to the answer on screen: drop anything still in flight
      return;
    }
    const timer = setTimeout(() => {
      if (latest.current !== key) void run(key);
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [key, run]);

  /** Evaluate now (Enter before the debounce ran). */
  const flush = useCallback(() => {
    if (key && shown.current !== key && latest.current !== key) void run(key);
  }, [key, run]);
  /** Evaluate the same request again (after a network error). */
  const retry = useCallback(() => {
    if (key) void run(key);
  }, [key, run]);

  return { evaluation, fresh: key != null && evaluation?.key === key, flush, retry };
}

// --- page -------------------------------------------------------------------------------------------------

type DealDeskProps = {
  /** `?customer=` — Customer detail links here (`dealHref`). */
  initialCustomer: string | null;
  /** `?kind=discount|reprice`. */
  initialKind: string | null;
};

/** S3 — Deal Desk: live verdict, submit, two-person override approvals and the request history. */
export function DealDesk({ initialCustomer, initialKind }: DealDeskProps) {
  const toast = useToast();
  const user = useCurrentUser();
  const margin = usePoll(getMarginCustomers, MARGIN_POLL_MS);
  const deals = usePoll(listDeals, DEALS_POLL_MS);
  const plans = usePoll(getPlans, PLANS_POLL_MS);
  const refreshDeals = deals.refresh;
  const view = unitFromSpec(margin.data?.unit);

  const show = useCallback(
    (o: Outcome) =>
      toast.show({
        kind: o.kind,
        title: o.title,
        body: o.code ? (
          <>
            {o.text} · <code>{o.code}</code>
          </>
        ) : (
          o.text
        ),
      }),
    [toast],
  );

  // --- approvals ----------------------------------------------------------------------------------------
  const [approving, setApproving] = useState<Deal | null>(null);
  const [approveBusy, setApproveBusy] = useState(false);
  const [approveError, setApproveError] = useState<string | null>(null);
  const opener = useRef<HTMLButtonElement | null>(null);
  const handled = useRef(false);
  const pendingHeading = useRef<HTMLHeadingElement>(null);

  const openApprove = (deal: Deal, from: HTMLButtonElement) => {
    opener.current = from;
    handled.current = false;
    setApproveError(null);
    setApproving(deal);
  };
  const closeApprove = () => {
    setApproving(null);
    setApproveError(null);
  };
  // Once handled, the request leaves the pending list, so focus goes to the list heading instead of the opener.
  const approveReturnFocus = () =>
    handled.current || !opener.current?.isConnected ? pendingHeading.current : opener.current;

  async function approve(reason: string) {
    const deal = approving;
    if (!deal || approveBusy) return;
    setApproveBusy(true);
    setApproveError(null);
    try {
      const result = await approveOverride(deal.id, reason);
      handled.current = true;
      setApproving(null);
      show(outcomeOf(result, deal.customer ?? "the customer"));
    } catch (err) {
      const error = toApiError(err);
      if (error.status === 502 || error.status === 409) {
        // 502: saved as failed (retry from the history). 409: someone else already handled it.
        handled.current = true;
        setApproving(null);
        show(failureOf(error, "approve the override"));
      } else {
        setApproveError(error.message); // 403 "Another finance admin must approve this.", 422 reason too short
      }
    } finally {
      setApproveBusy(false);
      refreshDeals();
    }
  }

  // --- retry / override from the history ---------------------------------------------------------------------
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(() => new Set());
  const withBusy = async (id: string, action: () => Promise<void>) => {
    setBusyIds((s) => new Set(s).add(id));
    try {
      await action();
    } finally {
      setBusyIds((s) => {
        const next = new Set(s);
        next.delete(id);
        return next;
      });
      refreshDeals();
    }
  };
  const retry = (deal: Deal) =>
    withBusy(deal.id, async () => {
      try {
        show(outcomeOf(await retryDeal(deal.id), deal.customer ?? "the customer"));
      } catch (err) {
        show(failureOf(toApiError(err), "retry the change"));
      }
    });
  /** Quote fields from each create response, shown at once rather than after the next poll. */
  const [quotes, setQuotes] = useState<Readonly<Record<string, Deal>>>({});
  // Set synchronously: two clicks dispatched before React re-renders must not both POST.
  const quoting = useRef<Set<string>>(new Set());
  const makeQuote = (deal: Deal) => {
    if (quoting.current.has(deal.id)) return;
    quoting.current.add(deal.id);
    return withBusy(deal.id, async () => {
      try {
        const made = await createQuote(deal.id);
        setQuotes((q) => ({ ...q, [deal.id]: made }));
      } catch (err) {
        show(failureOf(toApiError(err), "create the quote"));
      } finally {
        quoting.current.delete(deal.id);
      }
    });
  };
  const askOverride = (deal: Deal) =>
    withBusy(deal.id, async () => {
      try {
        show(outcomeOf(await requestOverride(deal.id), deal.customer ?? "the customer"));
      } catch (err) {
        show(failureOf(toApiError(err), "request the override"));
      }
    });

  const policy = margin.data?.policy;
  const dealsError = !deals.data && deals.error ? `Can't load requests right now. MarginPulse tries again every ${RETRY_MS / 1000} seconds.` : null;

  let main: ReactNode;
  if (margin.loading) {
    main = (
      <section className="card" aria-busy="true" aria-labelledby="req-title">
        <div className="card-head">
          <h2 id="req-title">New request</h2>
        </div>
        <p className="card-body muted">Loading customers…</p>
      </section>
    );
  } else if (!margin.data) {
    main = (
      <section className="card">
        <EmptyState tone="error" title="Can't load your customers">
          {margin.error?.message ? `${margin.error.message}. ` : ""}MarginPulse tries again every {RETRY_MS / 1000} seconds.
        </EmptyState>
      </section>
    );
  } else if (!margin.data.customers.length) {
    main = (
      <section className="card">
        <EmptyState
          icon="handshake"
          title="No customers yet."
          actions={
            <Link className="btn btn-primary" href="/dashboard/setup">
              Open setup
              <Icon name="arrowR" />
            </Link>
          }
        >
          Connect Stripe and import your subscriptions, then check deals against your floor here.
        </EmptyState>
      </section>
    );
  } else {
    main = (
      <RequestForm
        data={margin.data}
        plans={plans.data?.plans}
        plansError={!plans.data && plans.error ? plans.error.message : null}
        user={user}
        initialCustomer={initialCustomer}
        initialKind={initialKind}
        show={show}
        onSubmitted={() => {
          refreshDeals();
          margin.refresh();
        }}
      />
    );
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Deal Desk</h1>
          <p>
            Check a discount or plan change against your {policy ? `${pctCompact(policy.floor_bps)} floor` : "margin floor"}{" "}
            before you promise it. The verdict shows the math.
          </p>
        </div>
      </div>
      <div className="deals">
        {main}
        <PendingApprovals
          ref={pendingHeading}
          deals={deals.data?.pending}
          user={user}
          view={view}
          loading={deals.loading}
          errorText={dealsError}
          onApprove={openApprove}
        />
        <RequestHistory
          deals={deals.data?.items.map((d) =>
            d.quote_pdf_url || !quotes[d.id] ? d : { ...d, stripe_quote_id: quotes[d.id].stripe_quote_id, quote_pdf_url: quotes[d.id].quote_pdf_url }
          )}
          user={user}
          loading={deals.loading}
          errorText={dealsError}
          busy={busyIds}
          onRetry={retry}
          onRequestOverride={askOverride}
          onCreateQuote={makeQuote}
        />
      </div>
      <ApproveDialog
        view={view}
        key={approving?.id ?? "closed"}
        deal={approving}
        busy={approveBusy}
        error={approveError}
        onCancel={closeApprove}
        onApprove={approve}
        returnFocus={approveReturnFocus}
      />
    </>
  );
}

// --- new request + live verdict ---------------------------------------------------------------------------

type RequestFormProps = {
  data: MarginList;
  /** R-48: the tenant's plans from `GET /plans` (undefined while loading). */
  plans: Plan[] | undefined;
  plansError: string | null;
  user: Me | null;
  initialCustomer: string | null;
  initialKind: string | null;
  show(outcome: Outcome): void;
  onSubmitted(): void;
};

const DISCOUNT_OPTION: SegmentOption<DealKind> = { value: "discount", label: "Discount" };
const CHANGE_PLAN_OPTION: SegmentOption<DealKind> = { value: "reprice", label: "Change plan" };
const DURATION_OPTIONS: SegmentOption<DiscountDuration>[] = [
  { value: "once", label: "Next invoice only" },
  { value: "forever", label: "Every invoice" },
];

/** A plan option: name (+ "Current"), its tiers in words and the platform fee (UX spec F2: "each plan shows its tiers"). */
function planLabel(plan: Plan, current: boolean, view: UnitView): ReactNode {
  return (
    <>
      <span className="po-head">
        <span className="po-name">{plan.name}</span>
        {current ? <span className="tag">Current</span> : null}
      </span>
      <span className="po-tiers">{tierLine(plan.tiers, view)}</span>
      <span className="po-fee">{feeLine(plan)}</span>
    </>
  );
}

function RequestForm({ data, plans: planList, plansError, user, initialCustomer, initialKind, show, onSubmitted }: RequestFormProps) {
  const { customers, policy } = data;
  const view = unitFromSpec(data.unit);
  // A plan change needs somewhere to go: with fewer than two plans (once they are loaded) only discounts are offered.
  const canChangePlan = !planList || planList.length >= 2;
  const plans = (planList ?? []).map((p) => p.plan_key);
  const nameOf = (key: string) => planList?.find((p) => p.plan_key === key)?.name ?? planName(key);
  const ids = useId();
  const percentRef = useRef<HTMLInputElement>(null);
  const kindRef = useRef<HTMLDivElement>(null);

  const [pickedCustomer, setPickedCustomer] = useState<string | null>(initialCustomer);
  const [requestedKind, setKind] = useState<DealKind>(initialKind === "reprice" ? "reprice" : "discount");
  const kind: DealKind = canChangePlan ? requestedKind : "discount";
  const [percent, setPercent] = useState("");
  const [touched, setTouched] = useState(false);
  const [duration, setDuration] = useState<DiscountDuration>("once");
  const [pickedPlan, setPickedPlan] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [done, setDone] = useState<{ key: string; deal: Deal } | null>(null);
  const [focusKind, setFocusKind] = useState(false);
  /** The request whose blocked plan change someone tried to submit: its hint is flagged until the request changes. */
  const [flagged, setFlagged] = useState<string | null>(null);

  // Prefill (`?customer=`) when it matches; otherwise the first (worst-margin) customer.
  const customer: MarginSnapshot = customers.find((c) => c.end_customer_id === pickedCustomer) ?? customers[0];
  const plan =
    pickedPlan && pickedPlan !== customer.plan_key && plans.includes(pickedPlan) ? pickedPlan : otherPlan(customer, plans);

  const percentCheck = parsePercent(percent);
  let body: EvaluateDealBody | null = null;
  let idleText = "";
  if (kind === "discount") {
    if (percentCheck.ok) body = { end_customer_id: customer.end_customer_id, kind, percent_off: percentCheck.value };
    else idleText = percentCheck.error;
  } else if (plan) {
    body = { end_customer_id: customer.end_customer_id, kind, plan_key: plan };
  } else if (!planList) {
    idleText = plansError
      ? `Can't load your plans: ${plansError}. MarginPulse tries again every ${RETRY_MS / 1000} seconds.`
      : "Loading your plans…";
  } else if (!planList.length) {
    idleText = "No plans are set up yet.";
  } else {
    idleText = `${customer.name} is already on the only plan.`;
  }
  const key = body ? requestKey(body) : null;
  // What was sent also depends on the duration, which the verdict does not (evaluate ignores it).
  const sentKey = key && kind === "discount" ? `${key}|${duration}` : key;

  const live = useLiveEvaluation(body);
  const evaluation = body ? live.evaluation : null;
  const busy = body != null && !live.fresh;
  const decision = evaluation?.decision;
  const verdict: Verdict = decision ? verdictOf(decision, policy.enforcement_mode) : "idle";
  const isDone = done != null && done.key === sentKey;
  const blockedReprice = verdict === "blocked" && kind === "reprice";
  const canSubmit = Boolean(decision) && live.fresh && !blockedReprice && !isDone && !submitting;

  // Field error appears once typing settles (like the verdict), and clears as soon as the input is valid.
  const settledPercent = useSettled(percent, DEBOUNCE_MS);
  const settledCheck = parsePercent(settledPercent);
  const percentError = touched && !percentCheck.ok && !settledCheck.ok ? percentCheck.error : null;

  // Live region: one polite announcement per verdict change, never per evaluation (UX spec §8).
  const [announcement, setAnnouncement] = useState("");
  const announced = useRef("idle");
  const announceKey = body == null ? "idle" : live.fresh && decision ? `${customer.end_customer_id}|${kind}|${verdict}` : null;
  useEffect(() => {
    if (announceKey == null || announceKey === announced.current) return;
    announced.current = announceKey;
    setAnnouncement(announceKey === "idle" ? "" : `Verdict for ${customer.name}: ${VERDICT_WORDS[verdict]}.`);
  }, [announceKey, customer.name, verdict]);

  useEffect(() => {
    if (!focusKind) return;
    setFocusKind(false);
    kindRef.current?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus();
  }, [focusKind]);

  const tryPlan = () => {
    setKind("reprice");
    setFocusKind(true);
  };

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!body || !sentKey) {
      setTouched(true);
      percentRef.current?.focus();
      return;
    }
    if (!live.fresh) {
      live.flush(); // Enter before the debounce: check now; the user submits once the verdict shows
      return;
    }
    if (blockedReprice) {
      // The button is aria-disabled but still clickable: say why instead of doing nothing.
      setFlagged(sentKey);
      setAnnouncement(submitHint(kind, verdict));
      return;
    }
    if (!canSubmit) return;
    const name = customer.name;
    const action = verdict === "blocked" ? "request the override" : kind === "discount" ? "apply the discount" : "schedule the change";
    setSubmitting(true);
    try {
      let deal = await submitDeal(kind === "discount" ? { ...body, duration } : body);
      if (deal.status === "blocked" && deal.kind === "discount") {
        try {
          deal = await requestOverride(deal.id);
        } catch (err) {
          setDone({ key: sentKey, deal });
          show(failureOf(toApiError(err), "send it for approval"));
          return;
        }
      }
      setDone({ key: sentKey, deal });
      show(outcomeOf(deal, name));
    } catch (err) {
      show(failureOf(toApiError(err), action));
    } finally {
      setSubmitting(false);
      onSubmitted();
    }
  }

  const sliderValue = /^\d+$/.test(percent.trim()) ? Math.min(100, Math.max(1, Number(percent))) : 1;
  const onPercent = (value: string) => {
    setPercent(value);
    setTouched(true);
  };

  const hintId = `${ids}-hint`;
  // While a changed request is re-checked, the hint keeps the last verdict's words (the verdict card shows the
  // check, and the button stays aria-disabled until the new answer), so it doesn't flicker on every keystroke.
  // "Checking…" only when nothing comparable is on screen: the first verdict, or after switching request type.
  const comparable = decision != null && evaluation?.body.kind === kind;
  const hint = isDone
    ? "Sent. Change the request to send another."
    : comparable
      ? submitHint(kind, verdict)
      : busy
        ? "Checking against your floor…"
        : "";
  const hintFlagged = blockedReprice && flagged != null && flagged === sentKey;

  return (
    <div className="deal-grid">
      <section className="card" aria-labelledby="req-title">
        <div className="card-head">
          <h2 id="req-title">New request</h2>
        </div>
        <form className="card-body" onSubmit={onSubmit} noValidate>
          <div className="field">
            <label htmlFor={`${ids}-customer`}>Customer</label>
            <div className="control">
              <select
                id={`${ids}-customer`}
                className="select"
                value={customer.end_customer_id}
                onChange={(e) => setPickedCustomer(e.target.value)}
              >
                {customers.map((c) => (
                  <option key={c.end_customer_id} value={c.end_customer_id}>
                    {c.name} ({c.country}) — {nameOf(c.plan_key)}
                  </option>
                ))}
              </select>
              <span className="chev">
                <Icon name="chevD" />
              </span>
            </div>
          </div>

          <div className="field" ref={kindRef}>
            <SegmentedControl<DealKind>
              label="Request type"
              value={kind}
              options={canChangePlan ? [DISCOUNT_OPTION, CHANGE_PLAN_OPTION] : [DISCOUNT_OPTION]}
              onChange={setKind}
              block
            />
            {canChangePlan ? null : <p className="help">Add a second plan to offer plan changes.</p>}
          </div>

          {kind === "discount" ? (
            <>
              <div className="field">
                <label htmlFor={`${ids}-pct`}>Percent off</label>
                <div className="pct-row">
                  <div className="control">
                    <input
                      ref={percentRef}
                      id={`${ids}-pct`}
                      className="input"
                      type="text"
                      inputMode="numeric"
                      autoComplete="off"
                      value={percent}
                      onChange={(e) => onPercent(e.target.value)}
                      aria-invalid={percentError ? true : undefined}
                      aria-describedby={`${ids}-pct-help ${ids}-pct-err`}
                    />
                    <span className="trail" aria-hidden="true">
                      %
                    </span>
                  </div>
                  <input
                    className="range"
                    type="range"
                    min={1}
                    max={100}
                    step={1}
                    value={sliderValue}
                    aria-label="Percent off slider"
                    onChange={(e) => onPercent(e.target.value)}
                  />
                </div>
                <p className="help" id={`${ids}-pct-help`}>
                  Whole number, 1–100. The verdict updates as you type.
                </p>
                <p className="field-err" id={`${ids}-pct-err`}>
                  {percentError ? (
                    <>
                      <Icon name="alert" />
                      {percentError}
                    </>
                  ) : null}
                </p>
              </div>
              <div className="field">
                <span className="field-label" aria-hidden="true">
                  Applies to
                </span>
                <SegmentedControl<DiscountDuration> label="Applies to" value={duration} options={DURATION_OPTIONS} onChange={setDuration} block />
              </div>
            </>
          ) : (
            <div className="field">
              <span className="field-label" aria-hidden="true">
                New plan
              </span>
              {planList?.length ? (
                <SegmentedControl
                  label="New plan"
                  value={plan ?? ""}
                  block
                  className="plan-opts"
                  onChange={setPickedPlan}
                  options={planList.map((p) => ({
                    value: p.plan_key,
                    label: planLabel(p, p.plan_key === customer.plan_key, view),
                    disabled: p.plan_key === customer.plan_key,
                    disabledReason: `${customer.name} is already on ${p.name}.`,
                  }))}
                />
              ) : (
                <p className="help">{idleText || "Loading your plans…"}</p>
              )}
              <p className="help">
                Plan changes start at a new billing period, after your notice period. MarginPulse picks the date from
                the customer&apos;s Stripe clock when you schedule it.
              </p>
            </div>
          )}

          <div className="field">
            <span className="field-label">Requested by</span>
            <div className="req-by">
              <Icon name="user" />
              <span>{user?.email ?? "Checking who you are…"}</span>
              {user?.role ? <span className="tag">{ROLE_LABELS[user.role] ?? user.role}</span> : null}
            </div>
          </div>

          <div className="form-foot sticky">
            <button
              type="submit"
              className={`btn btn-primary${submitting ? " is-loading" : ""}`}
              aria-disabled={!canSubmit || undefined}
              aria-describedby={hint ? hintId : undefined}
            >
              {submitting ? <Icon name="spinner" spin /> : null}
              {submitLabel(kind, verdict)}
            </button>
            {hint ? (
              <span className={`small ${hintFlagged ? "hint-flag" : "muted"}`} id={hintId}>
                {hint}
              </span>
            ) : null}
          </div>
        </form>
      </section>

      <VerdictPanel
        view={view}
        customers={customers}
        floorBps={policy.floor_bps}
        mode={policy.enforcement_mode}
        evaluation={evaluation}
        idleText={idleText}
        busy={busy}
        duration={duration}
        done={isDone ? done!.deal : null}
        onTryPlan={kind === "discount" && canChangePlan ? tryPlan : undefined}
        onRetry={live.retry}
      />
      <div id="deal-announcer" className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>
    </div>
  );
}

// --- verdict panel ----------------------------------------------------------------------------------------

type VerdictPanelProps = {
  view: UnitView;
  customers: MarginSnapshot[];
  floorBps: number;
  mode: MarginList["policy"]["enforcement_mode"];
  evaluation: Evaluation | null;
  idleText: string;
  busy: boolean;
  duration: DiscountDuration;
  /** The deal just sent for this exact request. */
  done: Deal | null;
  onTryPlan?: () => void;
  onRetry(): void;
};

const WAITING = "Verdict updates as you type";

function evaluationErrorText(error: ApiError): string {
  if (error.status === 0) return "Can't reach MarginPulse. The verdict comes back when the connection does.";
  return error.message.endsWith(".") ? error.message : `${error.message}.`;
}

function DoneNote({ deal }: { deal: Deal }) {
  const dates = deal.kind === "reprice" ? datesLine(deal) : null;
  if (dates) {
    return (
      <p className="verdict-dates">
        <Icon name="calendar" />
        <span>{dates}</span>
      </p>
    );
  }
  if (deal.status === "override_pending") {
    return (
      <div className="strip info verdict-note">
        <Icon name="clock" />
        <p>Sent for approval. It waits under Pending approvals until another finance admin approves it.</p>
      </div>
    );
  }
  if (deal.status === "applied" || deal.status === "would_block") {
    return (
      <div className="strip good verdict-note">
        <Icon name="checkCircle" />
        <p>
          Applied{deal.stripe_object_id ? <> · <code>{deal.stripe_object_id}</code></> : null}
        </p>
      </div>
    );
  }
  return null;
}

function VerdictPanel({ view, customers, floorBps, mode, evaluation, idleText, busy, duration, done, onTryPlan, onRetry }: VerdictPanelProps) {
  if (!evaluation || idleText) {
    return (
      <VerdictCard
        verdict="idle"
        subtitle={WAITING}
        explanation={idleText || "Checking against your floor…"}
        busy={!idleText}
      />
    );
  }
  if (evaluation.error || !evaluation.decision) {
    return (
      <VerdictCard
        verdict="idle"
        subtitle={WAITING}
        explanation={evaluation.error ? evaluationErrorText(evaluation.error) : "No verdict yet."}
        busy={busy}
        actions={
          <button type="button" className="btn btn-secondary btn-sm" onClick={onRetry}>
            <Icon name="refresh" />
            Check again
          </button>
        }
      />
    );
  }

  const d = evaluation.decision;
  const req = evaluation.body;
  const verdict = verdictOf(d, mode);
  const evCustomer = customers.find((c) => c.end_customer_id === req.end_customer_id);
  const name = evCustomer?.name ?? "This customer";
  const subtitle =
    req.kind === "discount"
      ? `${name} · ${req.percent_off}% off · ${durationWords(duration)}`
      : `${name} · Move to ${planName(req.plan_key ?? "")}`;
  const { main, note } = splitExplanation(d.explanation);
  const showTryPlan = verdict === "blocked" && req.kind === "discount" && onTryPlan;

  return (
    <VerdictCard
      verdict={verdict}
      subtitle={subtitle}
      explanation={main}
      busy={busy}
      actions={
        showTryPlan ? (
          <button type="button" className="btn btn-ghost" onClick={onTryPlan}>
            Try a plan change instead
            <Icon name="arrowR" />
          </button>
        ) : undefined
      }
    >
      {done ? <DoneNote deal={done} /> : null}
      {note ? (
        <div className="strip info verdict-note">
          <Icon name="info" />
          <p>{note}</p>
        </div>
      ) : null}
      <MathCard
        view={view}
        costMicrosPerMin={d.cost_micros_per_min}
        basis={{ source: d.basis_source, minutes: d.volume_minutes }}
        floorBps={floorBps}
        minPriceMicrosPerMin={d.min_price_micros_per_min}
        priceMicrosPerMin={d.price_micros_per_min}
        priceLabel={req.kind === "discount" ? "Price after discount" : "Price after change"}
        priceHint={`at ${int(d.volume_minutes)} ${shortUnit(view, d.volume_minutes)} (30-day volume)`}
        marginBps={d.margin_bps_after}
        marginHint={evCustomer?.margin_bps != null ? `now ${pct(evCustomer.margin_bps)}` : undefined}
        status={d.allowed ? undefined : "below_floor"}
      />
    </VerdictCard>
  );
}
