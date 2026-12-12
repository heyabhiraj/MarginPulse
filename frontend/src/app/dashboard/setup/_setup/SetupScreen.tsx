"use client";

import Link from "next/link";
import { useEffect, useId, useState, type ReactNode } from "react";

import "./setup.css";
import { CheckoutLinkForm } from "../../../../components/CheckoutLinkForm";
import { CodeTabs } from "../../../../components/CodeTabs";
import { EmptyState } from "../../../../components/EmptyState";
import { Icon } from "../../../../components/Icon";
import { SegmentedControl, type SegmentOption } from "../../../../components/SegmentedControl";
import { useToast } from "../../../../components/Toast";
import { ReconcileCard } from "./ReconcileCard";
import { TeamCard } from "./TeamCard";
import { getMarginCustomers, getPlans, getSetupStatus, setMode, syncStripe, toApiError } from "../../../../lib/api";
import { feeLine, tierLine } from "../../../../lib/plans";
import type { EnforcementMode, Plan, SetupCheck, SetupStatus } from "../../../../lib/types";
import { unitOf, unitView, type UnitView } from "../../../../lib/units";
import { RETRY_MS, usePoll } from "../../../../lib/usePoll";
import { isFinanceAdmin, useCurrentUser } from "../../../../lib/useCurrentUser";
import { allOk, checksFor, formatDuration, modeCopy, modeToast, policyLine, usageCheckDetail } from "./model";
import { CUSTOMER_NOTE, EVENT_NOTE, SNIPPETS, usageSnippets } from "./snippets";

/** The snippets say `http://localhost:8000`; on a hosted dashboard they should point at this site (it proxies /api/v1). */
function withThisOrigin<T extends { code: string }>(snippets: T[]): T[] {
  if (typeof window === "undefined" || !window.location.origin) return snippets;
  return snippets.map((snippet) => ({ ...snippet, code: snippet.code.replaceAll("http://localhost:8000", window.location.origin) }));
}

/** Live checks refresh often enough that "First call received" turns green while the engineer watches (UX F4). */
const STATUS_POLL_MS = 3000;
const PLANS_POLL_MS = 60_000;

// --- pieces -----------------------------------------------------------------------------------------------

/** Markdown-style `code` spans → <code>, so a README sentence can be shown as written. */
function withCode(text: string): ReactNode[] {
  return text.split("`").map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part));
}

/**
 * One live check: its `detail` verbatim, with an icon and a word (never colour alone). A self-serve company reads the
 * first-call check as first usage.
 */
function CheckLine({ check, usage }: { check: SetupCheck; usage: boolean }) {
  const waiting = check.key === "first_call" && !check.ok;
  const tone = check.ok ? "ok" : waiting ? "wait" : "fail";
  const word = check.ok ? "Done: " : waiting ? "Waiting: " : "Needs attention: ";
  return (
    <li className={`check ${tone}`}>
      <Icon name={check.ok ? "checkCircle" : waiting ? "spinner" : "xCircle"} spin={waiting} />
      <span className="sr-only">{word}</span>
      <span>{usage && check.key === "first_call" ? usageCheckDetail(check.detail) : check.detail}</span>
    </li>
  );
}

function CheckList({ checks, usage = false }: { checks: SetupCheck[]; usage?: boolean }) {
  if (!checks.length) return null;
  return (
    <ul className="checks">
      {checks.map((c) => (
        <CheckLine key={c.key} check={c} usage={usage} />
      ))}
    </ul>
  );
}

function SetupStep({
  n,
  title,
  done,
  action,
  children,
}: {
  n: number;
  title: string;
  done: boolean;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <li className={`card step${done ? " done" : ""}`}>
      <span className="step-num" aria-hidden="true">
        {done ? <Icon name="check" /> : n}
      </span>
      <div className="step-main">
        <div className="step-head">
          <h2>
            {n}. {title}
            {/* A comma, not a leading space: accessible-name computation trims each child's text. */}
            <span className="sr-only">{done ? ", done" : ", not done yet"}</span>
          </h2>
          {action}
        </div>
        {children}
      </div>
    </li>
  );
}

function PlanTiers({ plans, view }: { plans: Plan[] | undefined; view: UnitView }) {
  if (!plans?.length) return null;
  return (
    <div className="tier-mini">
      {plans.map((plan) => (
        <div key={plan.plan_key}>
          <strong>{plan.name}</strong>
          <span>{tierLine(plan.tiers, view)}</span>
          <span>{feeLine(plan)}</span>
        </div>
      ))}
    </div>
  );
}

function SetupSkeleton() {
  return (
    <div className="setup" aria-busy="true">
      <span className="sr-only">Checking your setup…</span>
      <ol className="steps" aria-hidden="true">
        {[1, 2, 3, 4].map((n) => (
          <li key={n} className="card step">
            <span className="step-num">{n}</span>
            <div>
              <span className="sk" style={{ width: "40%", height: 16 }} />
              <span className="sk" style={{ width: "70%", height: 14, marginTop: 12 }} />
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

/** The self-serve company's examples (onboarding's Add customer uses the same), never Aurva's Harbor Telecare. */
const SELF_SERVE_PLACEHOLDERS = { name: "Contoso Law", ref: "contoso" };

/**
 * Item 9: a self-serve company's Checkout link subscribes the customer to its first card plan (Aurva's form sends no
 * `plan_key`, so the backend uses `standard`). Invoice plans can't use Checkout: those customers are added in
 * onboarding (the backend answers 409 "This plan bills by invoice. Use Add customer.").
 */
function SelfServeCheckout({ plans }: { plans: Plan[] | undefined }) {
  if (!plans) return null;
  if (!plans.length) {
    return (
      <p>
        Create a plan first: each customer subscribes to one of your plans. <Link href="/dashboard/onboarding">Open onboarding</Link>
      </p>
    );
  }
  const card = plans.find((p) => p.collection.method === "charge_automatically");
  if (!card) {
    return (
      <p>
        {plans.length === 1 ? `${plans[0].name} bills by invoice` : "Your plans bill by invoice"}, so customers are added
        with their billing email instead of Checkout.{" "}
        <Link href="/dashboard/onboarding">Add a customer in onboarding</Link>
      </p>
    );
  }
  return (
    <>
      <p>
        Send a Stripe Checkout link for {card.name}. The customer appears on Margin Pulse as soon as they pay.
      </p>
      <CheckoutLinkForm
        key={card.plan_key}
        planKey={card.plan_key}
        placeholders={SELF_SERVE_PLACEHOLDERS}
        refHint={
          <>
            Your ID for this customer; usage events send it as <code>customer</code>.
          </>
        }
      />
    </>
  );
}

// --- screen -----------------------------------------------------------------------------------------------

/** S6 — Setup: live integration checks, copy-paste snippets, Shadow/Enforce, Checkout onboarding (UX spec S6). */
export function SetupScreen() {
  const toast = useToast();
  const user = useCurrentUser();
  const finance = isFinanceAdmin(user);
  const status = usePoll(getSetupStatus, STATUS_POLL_MS);
  const plans = usePoll(getPlans, PLANS_POLL_MS);
  // A self-serve company sends usage events in its own unit; Aurva keeps the call-record snippets (byte-identical).
  const selfServe = user?.tenant?.source === "self_serve";
  // I1: `/plans` is fresh; `/auth/me` may have been read before the first plan picked the unit (as Plans does).
  const view = plans.data ? unitView(plans.data.unit, plans.data.unit_label) : unitOf(user);
  const customers = usePoll(getMarginCustomers, 30_000, selfServe);
  const ids = useId();
  const modeGateId = `${ids}-mode-gate`;
  const importGateId = `${ids}-import-gate`;

  // The chosen mode shows straight away; the next status poll confirms it.
  const [modeOverride, setModeOverride] = useState<EnforcementMode | null>(null);
  const [modeBusy, setModeBusy] = useState(false);
  const [importing, setImporting] = useState(false);
  const serverMode = status.data?.mode;
  useEffect(() => {
    if (modeOverride && serverMode === modeOverride) setModeOverride(null);
  }, [modeOverride, serverMode]);

  async function changeMode(next: EnforcementMode) {
    if (!finance || modeBusy) return;
    setModeBusy(true);
    setModeOverride(next);
    try {
      const result = await setMode(next);
      setModeOverride(result.mode);
      toast.show({
        kind: "info",
        title: result.mode === "shadow" ? "Shadow mode on" : "Enforcing",
        body: modeToast(result.mode, view),
      });
    } catch (err) {
      setModeOverride(null);
      toast.show({ kind: "error", title: "Couldn't change the mode", body: toApiError(err).message });
    } finally {
      setModeBusy(false);
      status.refresh();
    }
  }

  async function importSubscriptions() {
    if (!finance || importing) return;
    setImporting(true);
    try {
      const { imported } = await syncStripe();
      toast.show(
        imported > 0
          ? {
              title: "Subscriptions imported",
              body: `${imported} ${imported === 1 ? "subscription" : "subscriptions"} linked to ${selfServe ? "customers" : "contact centers"}.`,
            }
          : { kind: "info", title: "Nothing new to import", body: "Every Stripe subscription on your plans is already linked." },
      );
    } catch (err) {
      toast.show({ kind: "error", title: "Couldn't import subscriptions", body: toApiError(err).message });
    } finally {
      setImporting(false);
      status.refresh();
    }
  }

  const data: SetupStatus | undefined = status.data;
  const ttfc = data?.time_to_first_call_seconds;

  const head = (
    <div className="page-head">
      <div>
        <h1>Get MarginPulse running in 4 steps</h1>
        <p>Connect Stripe, send {selfServe ? "usage events" : "call records"}, then choose how strict MarginPulse should be.</p>
      </div>
      <div className="setup-chips">
        {user?.tenant?.source === "self_serve" ? (
          <Link className="btn btn-secondary btn-sm" href="/dashboard/onboarding">
            <Icon name="zap" />
            Open onboarding
          </Link>
        ) : null}
        {status.error && data ? (
          <span className="chip">
            <Icon name="pause" />
            {`Paused — retrying in ${RETRY_MS / 1000}s`}
          </span>
        ) : null}
        {ttfc != null ? (
          <span className="chip">
            <Icon name="clock" />
            {`Time to first ${selfServe ? "usage" : "call"}: ${formatDuration(ttfc)}`}
          </span>
        ) : null}
      </div>
    </div>
  );

  if (status.loading) {
    return (
      <>
        {head}
        <SetupSkeleton />
      </>
    );
  }
  if (!data) {
    return (
      <>
        {head}
        <section className="card">
          <EmptyState tone="error" title="Can't check your setup">
            {status.error?.message ? `${status.error.message}. ` : ""}MarginPulse tries again every {RETRY_MS / 1000} seconds.
          </EmptyState>
        </section>
      </>
    );
  }

  const checks = data.checks;
  const step1 = checksFor(checks, 1);
  const step2 = checksFor(checks, 2);
  const step3 = checksFor(checks, 3);
  const firstCall = checks.find((c) => c.key === "first_call");
  const webhooks = checks.filter((c) => c.key === "webhooks");
  const mode = modeOverride ?? data.mode;
  const lockReason = "Only finance admins can change the mode.";
  const modeOptions: SegmentOption<EnforcementMode>[] = [
    { value: "shadow", label: "Shadow: watch only", icon: "eye", disabled: !finance, disabledReason: lockReason },
    { value: "enforce", label: "Enforce: block & hold", icon: "shield", disabled: !finance, disabledReason: lockReason },
  ];

  return (
    <>
      {head}
      <div className="setup">
        <ol className="steps">
          <SetupStep n={1} title="Stripe connected" done={allOk(step1)}>
            <CheckList checks={step1} />
          </SetupStep>

          <SetupStep
            n={2}
            title="Pricing plans"
            done={allOk(step2)}
            action={
              <button
                type="button"
                className={`btn btn-secondary btn-sm${importing ? " is-loading" : ""}`}
                aria-disabled={!finance || importing || undefined}
                aria-describedby={finance ? undefined : importGateId}
                onClick={importSubscriptions}
              >
                {importing ? <Icon name="spinner" spin /> : <Icon name="download" />}
                Import existing subscriptions
              </button>
            }
          >
            <CheckList checks={step2} />
            <PlanTiers plans={plans.data?.plans} view={view} />
            {finance ? (
              <p className="step-note">
                Links subscriptions already on these plans in Stripe to {selfServe ? "customers" : "contact centers"} here.
              </p>
            ) : (
              <p className="gate step-note" id={importGateId}>
                <Icon name="lock" />
                Only finance admins can import subscriptions.
              </p>
            )}
          </SetupStep>

          <SetupStep n={3} title={selfServe ? "Send your first usage" : "Send your first call"} done={Boolean(firstCall?.ok)}>
            <CheckList checks={step3} usage={selfServe} />
            {firstCall?.ok ? (
              <Link className="step-link" href="/dashboard">
                See it on Margin Pulse
                <Icon name="arrowR" />
              </Link>
            ) : null}
            <CodeTabs
              snippets={withThisOrigin(
                selfServe
                  ? usageSnippets({
                      view,
                      customerRef: customers.data?.customers[0]?.external_ref ?? "your_customer_ref",
                      plan: plans.data?.plans[0],
                    })
                  : SNIPPETS,
              )}
              label="Snippet language"
            />
            <p className="key-row">
              <span>{withCode(CUSTOMER_NOTE)}</span>
              {selfServe ? (
                <span>{withCode(`\`quantity\` is in ${view.unit === "minutes" ? "seconds" : view.plural}; \`costs\` are your own cost components in USD.`)}</span>
              ) : null}
              <span>
                Put your API key in <code>X-API-Key</code>. Create one under{" "}
                <Link href="/dashboard/import">Quick check (CSV) → API keys</Link>; the full key is shown once.
              </span>
              <span>
                {selfServe ? (
                  withCode(EVENT_NOTE)
                ) : (
                  <>
                    Idempotent on <code>call_id</code> — resending is safe.
                  </>
                )}
              </span>
            </p>
          </SetupStep>

          <SetupStep n={4} title="Choose how strict to be" done>
            <p className="step-status">
              <span>
                Currently <strong>{mode === "shadow" ? "Shadow" : "Enforcing"}</strong>
              </span>
            </p>
            <div className="mode-row">
              <SegmentedControl<EnforcementMode>
                label="Mode"
                value={mode}
                options={modeOptions}
                onChange={changeMode}
                className="mode"
                describedBy={finance ? undefined : modeGateId}
              />
            </div>
            <p className="mode-desc">{modeCopy(mode, view)}</p>
            {finance ? null : (
              <p className="gate" id={modeGateId}>
                <Icon name="lock" />
                {lockReason}
              </p>
            )}
          </SetupStep>
        </ol>

        <div className="setup-side">
          <section className="card" aria-labelledby={`${ids}-policy`}>
            <h2 id={`${ids}-policy`}>Policy</h2>
            <p>{policyLine(data.policy, view)}</p>
          </section>
          <section className="card" aria-labelledby={`${ids}-hooks`}>
            <h2 id={`${ids}-hooks`}>Webhooks</h2>
            {webhooks.length ? <CheckList checks={webhooks} /> : <p>No webhook check reported.</p>}
          </section>
          <TeamCard finance={finance} />
          {selfServe && finance && user?.tenant?.features?.cancel_at_source ? <ReconcileCard view={view} /> : null}
          <section className="card side-checkout" aria-labelledby={`${ids}-new`}>
            <h2 id={`${ids}-new`}>New customer</h2>
            {selfServe ? (
              <SelfServeCheckout plans={plans.data?.plans} />
            ) : (
              <>
                <p>Send a Stripe Checkout link. The customer appears on Margin Pulse as soon as they pay.</p>
                <CheckoutLinkForm />
              </>
            )}
          </section>
        </div>
      </div>
    </>
  );
}
