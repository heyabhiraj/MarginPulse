"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import "./onboarding.css";
import { PlanForm } from "../../plans/_plans/PlansScreen";
import { modeCopy, modeToast } from "../../setup/_setup/model";
import { CUSTOMER_NOTE, EVENT_NOTE, usageSnippets } from "../../setup/_setup/snippets";
import { CheckoutLinkForm } from "../../../../components/CheckoutLinkForm";
import { CodeTabs } from "../../../../components/CodeTabs";
import { EmptyState } from "../../../../components/EmptyState";
import { Icon, type IconName } from "../../../../components/Icon";
import { SegmentedControl, type SegmentOption } from "../../../../components/SegmentedControl";
import { useToast } from "../../../../components/Toast";
import {
  addCustomer,
  connectStripe,
  createApiKey,
  createPlan,
  getMarginCustomers,
  getPlans,
  getSetupStatus,
  getStripeConnection,
  listApiKeys,
  setMode,
  toApiError,
} from "../../../../lib/api";
import { collectionLine, DEFAULT_NET_DAYS, feeLine, tierLine } from "../../../../lib/plans";
import type {
  EnforcementMode,
  MarginSnapshot,
  NewApiKey,
  Plan,
  PlanBody,
  PlanList,
  StripeConnected,
  StripeConnection,
} from "../../../../lib/types";
import { unitOf, unitView, type UnitView } from "../../../../lib/units";
import { RETRY_MS, usePoll } from "../../../../lib/usePoll";
import { isFinanceAdmin, useCurrentUser } from "../../../../lib/useCurrentUser";
import { onboardingState, onboards, STEPS, STRIPE_PERMISSIONS, type StepNo } from "./steps";

/** The first-usage check turns green while the engineer watches (UX F4); same cadence as Setup. */
const STATUS_POLL_MS = 3000;
/** A customer who pays through Checkout arrives by event pull, so step 3 polls fast until one exists. */
const CUSTOMERS_POLL_MS = 3000;
const SLOW_POLL_MS = 30_000;

export const COUNTRY_HINT =
  "Use the customer's billing country — Indian Stripe accounts can only bill customers outside India (e.g. US, GB).";
const DEFAULT_COUNTRY = "US";
const COUNTRY = /^[A-Za-z]{2}$/;
const EMAIL = /^[^\s@]+@[^\s@]+$/;

const CONNECT_FIRST = "Connect Stripe first: MarginPulse creates each plan in your Stripe account.";
const PLAN_FIRST = "Create a plan first: each customer subscribes to one of your plans.";
const CUSTOMER_FIRST = "Add a customer first: every usage event belongs to one.";
const FINISH_FIRST = "Finish steps 1–4 first.";
const MODE_LOCK = "Only finance admins can change the mode.";

// --- small pieces -----------------------------------------------------------------------------------------

/** Markdown-style `code` spans → <code>, so a README sentence can be shown as written. */
function withCode(text: string): ReactNode[] {
  return text.split("`").map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part));
}

function FieldError({ id, children }: { id: string; children?: ReactNode }) {
  return (
    <p className="field-err" id={id}>
      {children ? (
        <>
          <Icon name="alert" />
          {children}
        </>
      ) : null}
    </p>
  );
}

function Gate({ id, icon = "lock", children }: { id?: string; icon?: IconName; children: ReactNode }) {
  return (
    <p className="gate ob-gate" id={id}>
      <Icon name={icon} />
      <span>{children}</span>
    </p>
  );
}

/** A status line: icon + words, never colour alone. */
function StatusLine({ tone, icon, spin, children }: { tone: "ok" | "wait"; icon: IconName; spin?: boolean; children: ReactNode }) {
  return (
    <span className={`ob-line ${tone}`}>
      <Icon name={icon} spin={spin} />
      <span>{children}</span>
    </span>
  );
}

function OnboardingSkeleton() {
  return (
    <div aria-busy="true">
      <span className="sr-only">Checking your setup…</span>
      <ol className="ob-steps" aria-hidden="true">
        {STEPS.map((s) => (
          <li key={s.n} className="card ob-step">
            <div className="ob-sk">
              <span className="ob-num">{s.n}</span>
              <span className="sk" style={{ width: "40%", height: 16 }} />
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

// --- step 1: Connect Stripe -------------------------------------------------------------------------------

function Permissions() {
  return (
    <details className="ob-perms">
      <summary>Using a restricted key (rk_test_…)? It needs these permissions</summary>
      <dl>
        <div>
          <dt>Write</dt>
          <dd>{STRIPE_PERMISSIONS.write.join(", ")}</dd>
        </div>
        <div>
          <dt>Read</dt>
          <dd>{STRIPE_PERMISSIONS.read.join(", ")}</dd>
        </div>
      </dl>
      <p className="help">Without Account read, Stripe can&apos;t tell MarginPulse your account&apos;s name: add it below.</p>
    </details>
  );
}

/**
 * The key lives only in the uncontrolled password field: read once on submit, sent, then the field is cleared
 * whatever the outcome. It is never put in React state, storage or a log line.
 */
function ConnectStep({
  finance,
  connection,
  onConnected,
}: {
  finance: boolean;
  connection: StripeConnection;
  onConnected(result: StripeConnected): void;
}) {
  const ids = useId();
  const keyRef = useRef<HTMLInputElement>(null);
  const [label, setLabel] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  if (connection.connected) {
    return (
      <p className="ob-text">
        MarginPulse uses this key for your plans, customers and invoices, in Stripe test mode.
        {connection.account_id ? (
          <>
            {" "}
            Account <code>{connection.account_id}</code>.
          </>
        ) : null}
      </p>
    );
  }
  if (!finance) return <Gate>Only finance admins can connect Stripe.</Gate>;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const input = keyRef.current;
    const key = input?.value.trim() ?? "";
    if (!key) {
      setError("Paste your Stripe test key.");
      input?.focus();
      return;
    }
    setBusy(true);
    setError("");
    let connected: StripeConnected | null = null;
    try {
      connected = await connectStripe(key, label.trim() || undefined);
    } catch (err) {
      const e = toApiError(err);
      setError(
        e.code === "validation_error"
          ? "Paste a Stripe secret key (sk_test_…) or restricted key (rk_test_…)."
          : e.message || "Couldn't connect Stripe. Try again.",
      );
    } finally {
      if (input) input.value = "";
      setBusy(false);
    }
    if (connected) onConnected(connected);
    else keyRef.current?.focus();
  }

  return (
    <form className="ob-form" onSubmit={submit} noValidate>
      <p className="ob-text">
        Paste a test-mode secret key from Stripe → Developers → API keys. MarginPulse creates your plans and customers
        with it.
      </p>
      <div className="field">
        <label htmlFor={`${ids}-key`}>Stripe test key</label>
        <input
          ref={keyRef}
          id={`${ids}-key`}
          className="input mono"
          type="password"
          autoComplete="off"
          spellCheck={false}
          placeholder="sk_test_… or rk_test_…"
          maxLength={300}
          onChange={() => error && setError("")}
          aria-invalid={error ? true : undefined}
          aria-describedby={`${ids}-key-hint ${ids}-err`}
        />
        <p className="help" id={`${ids}-key-hint`}>
          Test mode only. Stored encrypted and never shown again.
        </p>
      </div>
      <div className="field">
        <label htmlFor={`${ids}-label`}>Account name (optional)</label>
        <input
          id={`${ids}-label`}
          className="input"
          value={label}
          maxLength={100}
          autoComplete="off"
          placeholder="Acme Legal"
          onChange={(e) => setLabel(e.target.value)}
          aria-describedby={`${ids}-label-hint`}
        />
        <p className="help" id={`${ids}-label-hint`}>
          Shown when a restricted key can&apos;t read your account name.
        </p>
      </div>
      <Permissions />
      <p className="field-err ob-err" id={`${ids}-err`} role="alert">
        {error ? (
          <>
            <Icon name="alert" />
            {error}
          </>
        ) : null}
      </p>
      <div className="ob-actions">
        <button type="submit" className={`btn btn-primary${busy ? " is-loading" : ""}`} aria-disabled={busy || undefined}>
          {busy ? <Icon name="spinner" spin /> : <Icon name="plug" />}
          Connect Stripe
        </button>
      </div>
    </form>
  );
}

// --- step 2: Unit and first plan --------------------------------------------------------------------------

/** The backend's sentence, except a schema 422 (client checks should prevent it), which gets plain words. */
function saveError(error: unknown): string {
  const err = toApiError(error);
  if (err.code === "validation_error") return "Some values weren't accepted. Check the plan and try again.";
  return err.message || "Couldn't save the plan. Try again.";
}

const planSummary = (plan: Plan, view: UnitView) =>
  `${plan.name}: ${tierLine(plan.tiers, view)} · ${feeLine(plan)} · ${collectionLine(plan.collection)}`;

function PlanStep({
  finance,
  connected,
  list,
  view,
  unitPicked,
  onCreated,
}: {
  finance: boolean;
  connected: boolean;
  list: PlanList;
  view: UnitView;
  unitPicked: boolean;
  onCreated(): void;
}) {
  const toast = useToast();
  const formId = `${useId()}-plan`;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!connected) return <Gate icon="info">{CONNECT_FIRST}</Gate>;
  if (list.plans.length) {
    return (
      <p className="ob-text">
        Customers subscribe to {list.plans.length === 1 ? "this plan" : "these plans"} in Stripe.{" "}
        <Link href="/dashboard/plans">Manage plans</Link>
      </p>
    );
  }
  if (!finance) return <Gate>Only finance admins can create plans.</Gate>;

  async function save(body: PlanBody) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const plan = await createPlan(body);
      toast.show({ title: "Plan created", body: `${plan.name} is ready in your Stripe account.` });
      onCreated();
    } catch (err) {
      setError(saveError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <p className="ob-text">
        Pick what you bill for, then set tier prices and a monthly fee. MarginPulse creates the product and prices in
        your Stripe test mode.
      </p>
      <PlanForm
        formId={formId}
        plan={null}
        unit={unitPicked ? view : null}
        busy={busy}
        error={error}
        onSubmit={save}
        onEdited={() => error && setError(null)}
      />
      <div className="ob-actions">
        <button type="submit" form={formId} className={`btn btn-primary${busy ? " is-loading" : ""}`} aria-disabled={busy || undefined}>
          {busy ? <Icon name="spinner" spin /> : null}
          Create plan
        </button>
      </div>
    </>
  );
}

// --- step 3: First customer -------------------------------------------------------------------------------

type CustomerField = "name" | "email" | "country" | "ref";
type CustomerErrors = Partial<Record<CustomerField, string>> & { form?: string };

function AddCustomerForm({ plan, onAdded }: { plan: Plan; onAdded(): void }) {
  const toast = useToast();
  const ids = useId();
  const [values, setValues] = useState<Record<CustomerField, string>>({ name: "", email: "", country: DEFAULT_COUNTRY, ref: "" });
  const [errors, setErrors] = useState<CustomerErrors>({});
  const [busy, setBusy] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  const days = plan.collection.days_until_due ?? DEFAULT_NET_DAYS;

  function validate(): CustomerErrors {
    const found: CustomerErrors = {};
    if (!values.name.trim()) found.name = "Enter the customer's name.";
    if (!EMAIL.test(values.email.trim())) found.email = "Enter the email Stripe sends invoices to.";
    if (!COUNTRY.test(values.country.trim())) found.country = "Use the two-letter country code, e.g. US or GB.";
    if (!values.ref.trim()) found.ref = "Enter your reference for this customer.";
    return found;
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const found = validate();
    setErrors(found);
    if (Object.keys(found).length) {
      formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
      return;
    }
    setBusy(true);
    try {
      const added = await addCustomer({
        name: values.name.trim(),
        email: values.email.trim(),
        country: values.country.trim().toUpperCase(),
        external_ref: values.ref.trim(),
        plan_key: plan.plan_key,
      });
      toast.show({ title: "Customer added", body: `${added.name} is on ${plan.name}. Stripe emails each invoice, due in ${days} days.` });
      setValues({ name: "", email: "", country: DEFAULT_COUNTRY, ref: "" });
      onAdded();
    } catch (err) {
      const e = toApiError(err);
      if (e.status === 409 && /external reference|already exists/i.test(e.message)) setErrors({ ref: "That customer reference already exists." });
      else if (e.code === "validation_error") setErrors({ form: "Some values weren't accepted. Check the customer and try again." });
      else setErrors({ form: e.message || "Couldn't add the customer. Try again." });
    } finally {
      setBusy(false);
    }
  }

  const field = (
    key: CustomerField,
    label: string,
    extra: { hint?: ReactNode; placeholder?: string; maxLength?: number; mono?: boolean; type?: string },
  ) => {
    const id = `${ids}-${key}`;
    const error = errors[key];
    return (
      <div className={`field co-${key}`}>
        <label htmlFor={id}>{label}</label>
        <input
          id={id}
          className={`input${extra.mono ? " mono" : ""}`}
          type={extra.type ?? "text"}
          value={values[key]}
          placeholder={extra.placeholder}
          maxLength={extra.maxLength}
          autoComplete="off"
          spellCheck={false}
          onChange={(e) => {
            const value = e.target.value;
            setValues((prev) => ({ ...prev, [key]: value }));
            if (errors[key] || errors.form) setErrors((prev) => ({ ...prev, [key]: undefined, form: undefined }));
          }}
          aria-invalid={error ? true : undefined}
          aria-describedby={extra.hint ? `${id}-hint ${id}-err` : `${id}-err`}
        />
        {extra.hint ? (
          <p className="help" id={`${id}-hint`}>
            {extra.hint}
          </p>
        ) : null}
        <FieldError id={`${id}-err`}>{error}</FieldError>
      </div>
    );
  };

  return (
    <form ref={formRef} className="co-form ob-customer" onSubmit={submit} noValidate>
      {field("name", "Customer name", { placeholder: "Contoso Law", maxLength: 200 })}
      {field("email", "Billing email", { placeholder: "ap@contoso.example", maxLength: 255, type: "email" })}
      {field("country", "Country", { hint: COUNTRY_HINT, placeholder: DEFAULT_COUNTRY, maxLength: 2 })}
      {field("ref", "Your reference", {
        hint: (
          <>
            Your ID for this customer; usage events send it as <code>customer</code>.
          </>
        ),
        placeholder: "contoso",
        maxLength: 100,
        mono: true,
      })}
      <p className="field-err co-err" role="alert">
        {errors.form ? (
          <>
            <Icon name="alert" />
            {errors.form}
          </>
        ) : null}
      </p>
      <button type="submit" className={`btn btn-primary btn-sm${busy ? " is-loading" : ""}`} aria-disabled={busy || undefined}>
        {busy ? <Icon name="spinner" spin /> : <Icon name="user" />}
        Add customer
      </button>
    </form>
  );
}

type PendingCheckout = { url: string; name: string };

function CustomerStep({
  plans,
  customers,
  pending,
  onCheckout,
  onAdded,
}: {
  plans: Plan[];
  customers: MarginSnapshot[];
  pending: PendingCheckout | null;
  onCheckout(pending: PendingCheckout): void;
  onAdded(): void;
}) {
  const [planKey, setPlanKey] = useState(plans[0]?.plan_key ?? "");
  if (!plans.length) return <Gate icon="info">{PLAN_FIRST}</Gate>;
  const plan = plans.find((p) => p.plan_key === planKey) ?? plans[0];
  const invoice = plan.collection.method === "send_invoice";
  const planOptions: SegmentOption<string>[] = plans.map((p) => ({
    value: p.plan_key,
    label: p.name,
    icon: p.collection.method === "send_invoice" ? "mail" : "card",
  }));

  return (
    <>
      {plans.length > 1 ? (
        <div className="field ob-plan-pick">
          <span className="field-label">Plan</span>
          <SegmentedControl<string> label="Plan" value={plan.plan_key} options={planOptions} onChange={setPlanKey} className="pay-seg" />
        </div>
      ) : null}
      {invoice ? (
        <>
          <p className="ob-text">
            {plan.name} bills by invoice (net {plan.collection.days_until_due ?? DEFAULT_NET_DAYS}). Add the customer
            here: Stripe emails each invoice.
          </p>
          <AddCustomerForm key={plan.plan_key} plan={plan} onAdded={onAdded} />
        </>
      ) : (
        <>
          <p className="ob-text">
            {plan.name} charges a card. Send a Stripe Checkout link: the customer appears here as soon as they pay. In
            test mode, pay with card 4242 4242 4242 4242.
          </p>
          <CheckoutLinkForm
            key={plan.plan_key}
            planKey={plan.plan_key}
            defaults={{ country: DEFAULT_COUNTRY }}
            countryHint={COUNTRY_HINT}
            placeholders={{ name: "Contoso Law", ref: "contoso" }}
            refHint={
              <>
                Your ID for this customer; usage events send it as <code>customer</code>.
              </>
            }
            onCreated={(url, customer) => onCheckout({ url, name: customer.name })}
          />
          {pending && !customers.length ? (
            <div className="ob-pending">
              <StatusLine tone="wait" icon="spinner" spin>
                {`Waiting for ${pending.name} to pay in Checkout…`}
              </StatusLine>
              <a className="btn btn-secondary btn-sm" href={pending.url} target="_blank" rel="noopener noreferrer">
                Open Checkout
                <Icon name="external" />
                <span className="sr-only">, opens in a new tab</span>
              </a>
            </div>
          ) : null}
        </>
      )}
    </>
  );
}

// --- step 4: Send first usage -----------------------------------------------------------------------------

function ApiKeyBox({ onCreated, created }: { onCreated(key: NewApiKey): void; created: NewApiKey | null }) {
  const [hasKey, setHasKey] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState<"" | "yes" | "no">("");

  useEffect(() => {
    let live = true;
    listApiKeys()
      .then((list) => live && setHasKey(list.items.some((k) => k.is_active)))
      .catch(() => live && setHasKey(false));
    return () => {
      live = false;
    };
  }, []);

  async function create() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      onCreated(await createApiKey("Onboarding"));
    } catch (err) {
      setError(toApiError(err).message || "Couldn't create an API key. Try again.");
    } finally {
      setBusy(false);
    }
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied("yes");
    } catch {
      setCopied("no");
    }
  }

  if (created) {
    return (
      <div className="ob-secret" role="status">
        <p>Your API key, already in the snippets below:</p>
        <p className="ob-key">
          <code>{created.api_key}</code>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => copy(created.api_key)}>
            <Icon name="copy" />
            Copy
          </button>
        </p>
        <p className="help">Copy it now. It won&apos;t be shown again.</p>
        {copied === "yes" ? <p className="help">Copied.</p> : null}
        {copied === "no" ? <p className="help">Couldn&apos;t copy. Select the key and press Ctrl or ⌘ C.</p> : null}
      </div>
    );
  }
  if (hasKey === null) return null;
  if (hasKey) {
    return (
      <p className="ob-text">
        You already have an API key: put it in <code>X-API-Key</code>. Lost it? Create another under{" "}
        <Link href="/dashboard/import">Quick check (CSV) → API keys</Link>.
      </p>
    );
  }
  return (
    <div className="ob-keyrow">
      <p className="ob-text">The snippets need an API key. It&apos;s shown once.</p>
      <button type="button" className={`btn btn-secondary btn-sm${busy ? " is-loading" : ""}`} aria-disabled={busy || undefined} onClick={create}>
        {busy ? <Icon name="spinner" spin /> : <Icon name="lock" />}
        Create API key
      </button>
      {error ? (
        <p className="field-err" role="alert">
          <Icon name="alert" />
          {error}
        </p>
      ) : null}
    </div>
  );
}

function UsageStep({
  view,
  plan,
  customerRef,
  created,
  onKey,
}: {
  view: UnitView;
  /** The first plan: its price sets the snippet's realistic costs (ruling S-12). */
  plan: Plan | undefined;
  customerRef: string | null;
  created: NewApiKey | null;
  onKey(key: NewApiKey): void;
}) {
  if (!customerRef) return <Gate icon="info">{CUSTOMER_FIRST}</Gate>;
  // `event_id` and `occurred_at` are computed when the snippet runs, never frozen here (I-2).
  const snippets = usageSnippets({ view, customerRef, plan, apiKey: created?.api_key });
  const what = view.unit === "minutes" ? "seconds" : view.plural;
  return (
    <>
      <p className="ob-text">
        Send one usage event with what it cost you. Run any snippet; the check above turns green when MarginPulse
        receives it.
      </p>
      <ApiKeyBox created={created} onCreated={onKey} />
      <CodeTabs snippets={snippets} label="Snippet language" />
      <p className="ob-notes">
        <span>{withCode(CUSTOMER_NOTE)}</span>
        <span>{withCode(`\`quantity\` is in ${what}; \`costs\` are your own cost components in USD.`)}</span>
        <span>{withCode(EVENT_NOTE)}</span>
      </p>
    </>
  );
}

// --- step 5: Go live --------------------------------------------------------------------------------------

function GoLiveStep({
  finance,
  view,
  mode,
  busy,
  complete,
  onMode,
  onFinish,
}: {
  finance: boolean;
  view: UnitView;
  mode: EnforcementMode;
  busy: boolean;
  complete: boolean;
  onMode(mode: EnforcementMode): void;
  onFinish(): void;
}) {
  const ids = useId();
  const modeOptions: SegmentOption<EnforcementMode>[] = [
    { value: "shadow", label: "Shadow: watch only", icon: "eye", disabled: !finance, disabledReason: MODE_LOCK },
    { value: "enforce", label: "Enforce: block & hold", icon: "shield", disabled: !finance, disabledReason: MODE_LOCK },
  ];
  return (
    <>
      <p className="ob-text">
        Start in Shadow and switch to Enforce once you trust the numbers. You can change this any time in Setup.
      </p>
      <SegmentedControl<EnforcementMode>
        label="Mode"
        value={mode}
        options={modeOptions}
        onChange={(next) => !busy && onMode(next)}
        className="mode ob-mode"
        describedBy={finance ? `${ids}-desc` : `${ids}-desc ${ids}-gate`}
      />
      <p className="ob-mode-desc" id={`${ids}-desc`}>
        {modeCopy(mode, view)}
      </p>
      {finance ? null : <Gate id={`${ids}-gate`}>{MODE_LOCK}</Gate>}
      <div className="ob-actions">
        <button
          type="button"
          className="btn btn-primary"
          aria-disabled={!complete || undefined}
          aria-describedby={complete ? undefined : `${ids}-finish`}
          onClick={() => complete && onFinish()}
        >
          Finish
          <Icon name="arrowR" />
        </button>
        {complete ? null : (
          <Gate id={`${ids}-finish`} icon="info">
            {FINISH_FIRST}
          </Gate>
        )}
      </div>
    </>
  );
}

// --- screen -----------------------------------------------------------------------------------------------

/**
 * `/dashboard/onboarding` (self-serve spec §10): Connect Stripe → Unit and first plan → First customer → Send first
 * usage → Go live. Every "done" is a live check; the first unfinished step is open, and when it completes the next
 * one opens. Any step can be opened to review it; a step whose prerequisite isn't done says what it waits for.
 */
export function OnboardingScreen() {
  const router = useRouter();
  const toast = useToast();
  const user = useCurrentUser();
  const finance = isFinanceAdmin(user);
  const ids = useId();

  // Only a self-serve company onboards here: nothing polls until `/auth/me` says so, and never for seeded ones.
  // `/setup/status` asks Stripe for the account on every call, so it polls fast only while the first usage event
  // is awaited, then every 30 s (a mode change refreshes it at once).
  // Only finance admins can do any step, so a deal-desk user polls nothing.
  const active = onboards(user) && finance;
  const [fastCustomers, setFastCustomers] = useState(true);
  const [fastStatus, setFastStatus] = useState(true);
  const connection = usePoll(getStripeConnection, SLOW_POLL_MS, active);
  const plans = usePoll(getPlans, SLOW_POLL_MS, active);
  const margin = usePoll(getMarginCustomers, fastCustomers ? CUSTOMERS_POLL_MS : SLOW_POLL_MS, active);
  const status = usePoll(getSetupStatus, fastStatus ? STATUS_POLL_MS : SLOW_POLL_MS, active);

  // Lifted out of steps 3 and 4, whose panels unmount when collapsed: a Checkout link waiting to be paid, and an API
  // key shown once (React state only: never stored or logged).
  const [pendingCheckout, setPendingCheckout] = useState<PendingCheckout | null>(null);
  const [createdKey, setCreatedKey] = useState<NewApiKey | null>(null);

  // The PUT's answer shows straight away; the next connection poll confirms it.
  const [justConnected, setJustConnected] = useState<StripeConnected | null>(null);
  const [modeOverride, setModeOverride] = useState<EnforcementMode | null>(null);
  const [modeBusy, setModeBusy] = useState(false);
  const serverMode = status.data?.mode;
  useEffect(() => {
    if (modeOverride && serverMode === modeOverride) setModeOverride(null);
  }, [modeOverride, serverMode]);

  const conn: StripeConnection | undefined =
    connection.data && !connection.data.connected && justConnected
      ? { connected: true, ...justConnected }
      : connection.data;
  const state =
    user && conn && plans.data && margin.data && status.data
      ? onboardingState({ me: user, connection: conn, plans: plans.data, customers: margin.data.customers.length, status: status.data })
      : null;

  const [open, setOpen] = useState<StepNo | null>(null);
  const followed = useRef<StepNo | null>(null);
  const focusNext = useRef(false);
  const heads = useRef<Partial<Record<StepNo, HTMLButtonElement | null>>>({});
  const current = state?.current;
  useEffect(() => {
    if (current == null || followed.current === current) return;
    // Follow the wizard forward: the new first unfinished step opens. On a change (not the first load), focus
    // moves to its heading if the finished step's form took focus with it.
    focusNext.current = followed.current !== null;
    followed.current = current;
    setOpen(current);
  }, [current]);
  useEffect(() => {
    if (!focusNext.current || open == null) return;
    focusNext.current = false;
    const active = document.activeElement;
    if (!active || active === document.body) heads.current[open]?.focus();
  }, [open]);

  const customersDone = state?.done[2] ?? false;
  const firstUsageDone = state?.done[3] ?? false;
  useEffect(() => setFastCustomers(!customersDone), [customersDone]);
  useEffect(() => setFastStatus(!firstUsageDone), [firstUsageDone]);

  // One polite announcement per step that turns done while the page is open (never on load, never per poll).
  const [announcement, setAnnouncement] = useState("");
  const seen = useRef<boolean[] | null>(null);
  const doneKey = state?.done.join(",");
  useEffect(() => {
    if (doneKey == null || current == null) return;
    const now = doneKey.split(",").map((d) => d === "true");
    const before = seen.current;
    seen.current = now;
    if (!before) return;
    // Step 4 announces itself (its check line is a status region).
    const finished = STEPS.filter((s) => s.n !== 4 && now[s.n - 1] && !before[s.n - 1]);
    if (!finished.length) return;
    const next = STEPS.find((s) => s.n === current && !now[s.n - 1]);
    setAnnouncement(`${finished.map((s) => `${s.title}: done.`).join(" ")}${next ? ` Next: ${next.title}.` : ""}`);
  }, [doneKey, current]);

  async function changeMode(next: EnforcementMode, view: UnitView) {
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

  const doneCount = state ? state.done.filter(Boolean).length : 0;
  const head = (
    <div className="page-head">
      <div>
        <h1>Get started</h1>
        <p>Four quick steps from your Stripe test key to your first margin number, about 3 minutes. Going live is optional: every workspace starts in shadow mode and blocks nothing until you switch it on.</p>
      </div>
      {state ? (
        <span className="chip">
          <Icon name="checkCircle" />
          {`${doneCount} of 5 steps done`}
        </span>
      ) : null}
    </div>
  );

  if (user && !onboards(user)) {
    return (
      <>
        {head}
        <section className="card">
          <EmptyState
            icon="plug"
            title="This workspace is already set up"
            actions={
              <Link className="btn btn-primary" href="/dashboard/setup">
                Open Setup
                <Icon name="arrowR" />
              </Link>
            }
          >
            Seeded workspaces use the platform Stripe key and plans from make stripe-bootstrap. Setup shows their live
            checks.
          </EmptyState>
        </section>
      </>
    );
  }

  if (user && !finance) {
    return (
      <>
        {head}
        <section className="card">
          <EmptyState icon="shield" title="Onboarding is for finance admins">
            Only finance admins can connect Stripe, create plans and change the mode. Ask yours to finish getting started.
          </EmptyState>
        </section>
      </>
    );
  }

  const loading = !state && (connection.loading || plans.loading || margin.loading || status.loading || !user);
  if (loading) {
    return (
      <>
        {head}
        <OnboardingSkeleton />
      </>
    );
  }
  if (!state || !conn || !plans.data || !margin.data || !status.data) {
    const error = connection.error ?? plans.error ?? margin.error ?? status.error;
    return (
      <>
        {head}
        <section className="card">
          <EmptyState tone="error" title="Can't check your setup">
            {error?.message ? `${error.message}. ` : ""}MarginPulse tries again every {RETRY_MS / 1000} seconds.
          </EmptyState>
        </section>
      </>
    );
  }

  const list = plans.data;
  const customers = margin.data.customers;
  const unitPicked = Boolean(user?.tenant?.usage_unit) || list.plans.length > 0;
  // `/plans` is fresh; `/auth/me` was read when the session started, before the unit was picked.
  const view = list.plans.length ? unitView(list.unit, list.unit_label) : unitOf(user);
  const mode = modeOverride ?? status.data.mode;
  const firstCustomer = customers[0];

  const summaries: Record<StepNo, ReactNode> = {
    1: state.done[0] ? (
      <StatusLine tone="ok" icon="checkCircle">
        {`Connected to ${conn.account_name ?? "your Stripe account"}`}
      </StatusLine>
    ) : null,
    2: list.plans.length ? (
      <StatusLine tone="ok" icon="checkCircle">
        {list.plans.map((p) => planSummary(p, view)).join(" | ")}
      </StatusLine>
    ) : null,
    3: firstCustomer ? (
      <StatusLine tone="ok" icon="checkCircle">
        {`First customer: ${firstCustomer.name} (${firstCustomer.external_ref})`}
      </StatusLine>
    ) : null,
    4: state.done[2] || state.done[3] ? (
      <>
        <p role="status" className="ob-status">
          {state.done[3] ? (
            <StatusLine tone="ok" icon="checkCircle">
              First usage received
            </StatusLine>
          ) : (
            <StatusLine tone="wait" icon="spinner" spin>
              Waiting for your first usage event…
            </StatusLine>
          )}
        </p>
        {state.done[3] ? (
          <Link className="ob-link" href="/dashboard">
            See your margin on Margin Pulse
            <Icon name="arrowR" />
          </Link>
        ) : null}
      </>
    ) : null,
    5: state.done[3] ? (
      <StatusLine tone={mode === "enforce" ? "ok" : "wait"} icon={mode === "enforce" ? "shield" : "eye"}>
        {mode === "enforce" ? "Enforcing" : "Shadow: watching only"}
      </StatusLine>
    ) : null,
  };

  const panel = (n: StepNo): ReactNode => {
    switch (n) {
      case 1:
        return (
          <ConnectStep
            finance={finance}
            connection={conn}
            onConnected={(result) => {
              setJustConnected(result);
              connection.refresh();
              status.refresh();
            }}
          />
        );
      case 2:
        return (
          <PlanStep
            finance={finance}
            connected={state.done[0]}
            list={list}
            view={view}
            unitPicked={unitPicked}
            onCreated={() => {
              plans.refresh();
              status.refresh();
            }}
          />
        );
      case 3:
        return (
          <CustomerStep
            plans={list.plans}
            customers={customers}
            pending={pendingCheckout}
            onCheckout={setPendingCheckout}
            onAdded={margin.refresh}
          />
        );
      case 4:
        return (
          <UsageStep
            view={view}
            plan={list.plans[0]}
            customerRef={firstCustomer?.external_ref ?? null}
            created={createdKey}
            onKey={setCreatedKey}
          />
        );
      case 5:
        return (
          <GoLiveStep
            finance={finance}
            view={view}
            mode={mode}
            busy={modeBusy}
            complete={state.complete}
            onMode={(next) => changeMode(next, view)}
            onFinish={() => router.push("/dashboard")}
          />
        );
    }
  };

  return (
    <>
      {head}
      <ol className="ob-steps">
        {STEPS.map(({ n, title }) => {
          const done = state.done[n - 1];
          const isCurrent = !done && state.current === n;
          const isOpen = open === n;
          const word = done ? "Done" : isCurrent ? "Current step" : "Not started";
          const headId = `${ids}-head-${n}`;
          const panelId = `${ids}-panel-${n}`;
          return (
            <li key={n} className={`card ob-step${done ? " done" : ""}${isCurrent ? " current" : ""}${isOpen ? " open" : ""}`}>
              <h2 className="ob-h">
                <button
                  ref={(el) => {
                    heads.current[n] = el;
                  }}
                  type="button"
                  id={headId}
                  className="ob-toggle"
                  aria-expanded={isOpen}
                  aria-controls={panelId}
                  aria-current={isCurrent ? "step" : undefined}
                  onClick={() => setOpen(isOpen ? null : n)}
                >
                  <span className="ob-num" aria-hidden="true">
                    {done ? <Icon name="check" /> : n}
                  </span>
                  <span className="ob-title">{title}</span>
                  <span className={`ob-state${done ? " ok" : isCurrent ? " now" : ""}`}>
                    <Icon name={done ? "checkCircle" : isCurrent ? "arrowR" : "dashed"} />
                    {/* Name: "Connect Stripe, Done" (a leading space in its own node would be trimmed away). */}
                    <span aria-hidden="true">{word}</span>
                    <span className="sr-only">{`, ${word}`}</span>
                  </span>
                  <Icon name={isOpen ? "chevU" : "chevD"} className="ob-chev" />
                </button>
              </h2>
              {summaries[n] ? <div className="ob-summary">{summaries[n]}</div> : null}
              <div className="ob-panel" id={panelId} role="region" aria-labelledby={headId} hidden={!isOpen}>
                {isOpen ? panel(n) : null}
              </div>
            </li>
          );
        })}
      </ol>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </p>
    </>
  );
}
