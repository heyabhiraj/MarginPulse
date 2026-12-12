"use client";

import Link from "next/link";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import "./plans.css";
import { Drawer } from "../../../../components/Drawer";
import { EmptyState } from "../../../../components/EmptyState";
import { Icon } from "../../../../components/Icon";
import { SegmentedControl, type SegmentOption } from "../../../../components/SegmentedControl";
import { TierEditor } from "../../../../components/TierEditor";
import { useToast } from "../../../../components/Toast";
import { createPlan, getPlans, getStripeConnection, toApiError, updatePlan } from "../../../../lib/api";
import { DEFAULT_NET_DAYS, collectionLine, feeLine, stripeUrl, tierLine } from "../../../../lib/plans";
import type { Collection, Plan, PlanBody, StripeConnection, Unit } from "../../../../lib/types";
import { RETRY_MS, usePoll } from "../../../../lib/usePoll";
import { isFinanceAdmin, useCurrentUser } from "../../../../lib/useCurrentUser";
import {
  draftsFromTiers,
  parseUsdToMicros,
  pricePer,
  readTierDrafts,
  unitOf,
  unitView,
  type TierDraft,
  type UnitView,
} from "../../../../lib/units";

/** Plans change only when someone saves one here; a slow poll picks up a teammate's change. */
const PLANS_POLL_MS = 60_000;
/** Backend `MAX_PLANS`. */
export const MAX_PLANS = 3;
const MAX_FEE_CENTS = 10_000_000; // backend PlanIn.platform_fee_cents
const MICROS_PER_CENT = 10_000;

export const EDIT_NOTICE =
  "Saving creates new Stripe prices. Existing customers keep their current prices until you move them with a plan change in Deal Desk.";
const SEEDED_NOTE = "Seeded workspaces manage plans with";
const FINANCE_ONLY = "Only finance admins can create or edit plans.";
const CONNECT_FIRST = "Connect Stripe first: MarginPulse creates each plan in your Stripe account.";
const TOO_MANY = `A company can have at most ${MAX_PLANS} plans.`;

const UNIT_OPTIONS: SegmentOption<Unit | "">[] = [
  { value: "minutes", label: "Minutes" },
  { value: "tokens", label: "Tokens" },
  { value: "requests", label: "Requests" },
  { value: "custom", label: "Custom" },
];
/** Backend `PlanIn.unit_label`: a singular, lowercase label. */
const CUSTOM_LABEL = /^[a-z][a-z ]*$/;

// --- form model -------------------------------------------------------------------------------------------

type FormState = {
  name: string;
  unit: Unit | null;
  label: string;
  fee: string;
  tiers: TierDraft[];
  method: Collection["method"];
  weighted: boolean;
  target: string;
};
type FormErrors = { name?: string; unit?: string; label?: string; fee?: string; tiers?: boolean; target?: string };

/** Cents → the fee field's text: 50000 → `500`, 4999 → `49.99`, 0 → `` (no fee). */
function feeText(cents: number): string {
  if (!cents) return "";
  const whole = Math.floor(cents / 100);
  return cents % 100 ? `${whole}.${String(cents % 100).padStart(2, "0")}` : String(whole);
}

function initialForm(plan: Plan | null): FormState {
  if (!plan) return { name: "", unit: null, label: "", fee: "", tiers: [{ up_to: "", price: "" }], method: "charge_automatically", weighted: false, target: "60" };
  return {
    name: plan.name,
    unit: null,
    label: "",
    fee: feeText(plan.platform_fee_cents),
    tiers: draftsFromTiers(plan.tiers),
    method: plan.collection.method,
    weighted: plan.billing_basis === "cost_weighted",
    target: String(plan.target_margin_pct ?? 60),
  };
}

const normalLabel = (text: string) => text.trim().toLowerCase().split(/\s+/).filter(Boolean).join(" ");

/**
 * The form → a `PlanBody` (backend `PlanIn`), or the field errors. `pickUnit` sends the unit, as the first plan
 * must; later plans leave it out (the backend keeps the company's unit).
 */
function planBody(form: FormState, pickUnit: boolean, netDays: number): { body: PlanBody | null; errors: FormErrors } {
  const errors: FormErrors = {};
  const name = form.name.trim();
  if (!name) errors.name = "Enter a name for the plan.";

  const label = normalLabel(form.label);
  if (pickUnit) {
    if (!form.unit) errors.unit = "Choose a unit for your first plan.";
    else if (form.unit === "custom" && (!CUSTOM_LABEL.test(label) || label.length > 30)) {
      errors.label = "Use lowercase letters and spaces, e.g. page.";
    }
  }

  let fee = 0;
  if (form.fee.trim()) {
    const micros = parseUsdToMicros(form.fee);
    if (micros == null || micros % MICROS_PER_CENT) errors.fee = "Enter the fee in dollars and cents, e.g. 500 or 49.99.";
    else if (micros / MICROS_PER_CENT > MAX_FEE_CENTS) errors.fee = "Enter at most $100,000.";
    else fee = micros / MICROS_PER_CENT;
  }

  let target = 0;
  if (form.weighted) {
    target = Number(form.target);
    if (!Number.isInteger(target) || target < 5 || target > 90) errors.target = "Enter a whole number from 5 to 90.";
  }

  const { tiers } = readTierDrafts(form.tiers);
  if (!tiers) errors.tiers = true;
  if (Object.keys(errors).length || !tiers) return { body: null, errors };

  const body: PlanBody = {
    name,
    platform_fee_cents: fee,
    tiers: tiers.map((t) => ({ up_to_display: t.up_to, unit_amount_micros: t.unit_amount_micros })),
    collection: { method: form.method, days_until_due: form.method === "send_invoice" ? netDays : null },
  };
  if (form.weighted) {
    body.billing_basis = "cost_weighted";
    body.target_margin_pct = target;
  }
  if (pickUnit && form.unit) {
    body.unit = form.unit;
    if (form.unit === "custom") body.unit_label = label;
  }
  return { body, errors };
}

/** The backend's sentence, except a schema 422 (client checks should prevent it), which gets plain words. */
function saveError(error: unknown): string {
  const err = toApiError(error);
  if (err.code === "validation_error") return "Some values weren't accepted. Check the plan and try again.";
  return err.message || "Couldn't save the plan. Try again.";
}

// --- pieces -----------------------------------------------------------------------------------------------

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

function StripeIds({ plan, accountId }: { plan: Plan; accountId: string | null }) {
  const rows: { label: string; id: string | null; kind: "prices" | "products" }[] = [
    { label: "Product", id: plan.stripe.product_id, kind: "products" },
    { label: "Usage price", id: plan.stripe.metered_price_id, kind: "prices" },
    { label: "Fee price", id: plan.stripe.platform_price_id, kind: "prices" },
  ];
  const present = rows.filter((r) => r.id);
  if (!present.length) return <span className="muted">Not in Stripe yet</span>;
  return (
    <ul className="stripe-ids">
      {present.map((row) => (
        <li key={row.label}>
          <span className="sid-label">{row.label}</span>
          <a href={stripeUrl(row.kind, row.id as string, accountId)} target="_blank" rel="noopener noreferrer">
            <code>{row.id}</code>
            <Icon name="external" />
            <span className="sr-only">, opens Stripe in a new tab</span>
          </a>
        </li>
      ))}
    </ul>
  );
}

function PlanCard({
  plan,
  view,
  accountId,
  edit,
}: {
  plan: Plan;
  view: UnitView;
  accountId: string | null;
  edit?: { blocked: boolean; describedBy?: string; onEdit(): void };
}) {
  const invoice = plan.collection.method === "send_invoice";
  return (
    <li className="card plan-card">
      <div className="plan-head">
        <div>
          <h2>{plan.name}</h2>
          <p className="small muted">
            Version {plan.version} · <code>{plan.plan_key}</code>
          </p>
        </div>
        {edit ? (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            aria-label={`Edit ${plan.name}`}
            aria-disabled={edit.blocked || undefined}
            aria-describedby={edit.blocked ? edit.describedBy : undefined}
            onClick={() => {
              if (!edit.blocked) edit.onEdit();
            }}
          >
            Edit
          </button>
        ) : null}
      </div>
      <dl className="plan-facts">
        <div>
          <dt>Usage</dt>
          <dd className="num">{tierLine(plan.tiers, view)}</dd>
        </div>
        <div>
          <dt>Platform fee</dt>
          <dd className="num">{feeLine(plan)}</dd>
        </div>
        {plan.billing_basis === "cost_weighted" ? (
          <div>
            <dt>Billing basis</dt>
            <dd>Cost-weighted · {plan.target_margin_pct}% target margin</dd>
          </div>
        ) : null}
        <div>
          <dt>Customers pay by</dt>
          <dd className="pay">
            <Icon name={invoice ? "mail" : "card"} />
            {collectionLine(plan.collection)}
          </dd>
        </div>
        <div>
          <dt>In Stripe (test mode)</dt>
          <dd>
            <StripeIds plan={plan} accountId={accountId} />
          </dd>
        </div>
      </dl>
    </li>
  );
}

function PlansSkeleton() {
  return (
    <div aria-busy="true">
      <span className="sr-only">Loading your plans…</span>
      <ul className="plan-list" aria-hidden="true">
        {[1, 2].map((n) => (
          <li key={n} className="card plan-card">
            <span className="sk" style={{ width: "30%", height: 18 }} />
            <span className="sk" style={{ width: "80%", height: 14, marginTop: 16 }} />
            <span className="sk" style={{ width: "50%", height: 14, marginTop: 10 }} />
          </li>
        ))}
      </ul>
    </div>
  );
}

// --- form -------------------------------------------------------------------------------------------------

type PlanFormProps = {
  formId: string;
  /** The plan being edited; null for a new plan. */
  plan: Plan | null;
  /** The company's unit, once it has one; null shows the unit picker (first plan only). */
  unit: UnitView | null;
  busy: boolean;
  error: string | null;
  onSubmit(body: PlanBody): void;
  onEdited(): void;
};

/**
 * New plan / Edit plan (self-serve spec §4, §10): name, unit (first plan only), monthly fee, tiers with the live
 * example, and how customers pay. Checked here first so the backend's 422 never shows; Stripe's refusal (502) and
 * conflicts (409) come back as `error`.
 */
export function PlanForm({ formId, plan, unit, busy, error, onSubmit, onEdited }: PlanFormProps) {
  const ids = useId();
  const [form, setForm] = useState<FormState>(() => initialForm(plan));
  const [errors, setErrors] = useState<FormErrors>({});
  const [tried, setTried] = useState(false);
  const [focusError, setFocusError] = useState(0);
  const formRef = useRef<HTMLFormElement>(null);
  const pickUnit = unit == null;
  const netDays = plan?.collection.method === "send_invoice" ? plan.collection.days_until_due ?? DEFAULT_NET_DAYS : DEFAULT_NET_DAYS;
  const view = unit ?? (form.unit ? unitView(form.unit, form.unit === "custom" ? normalLabel(form.label) : null) : null);

  // After a failed submit, move focus to the first field that needs attention (UX spec §8).
  useEffect(() => {
    if (!focusError) return;
    const target = formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]');
    // A radio group isn't focusable itself: land on its tab stop (the checked option, or the first).
    (target?.getAttribute("role") === "radiogroup" ? target.querySelector<HTMLElement>('[tabindex="0"]') : target)?.focus();
  }, [focusError]);

  const update = (change: Partial<FormState>) => {
    setForm((prev) => ({ ...prev, ...change }));
    onEdited();
    if (tried) setErrors(planBody({ ...form, ...change }, pickUnit, netDays).errors);
  };

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const result = planBody(form, pickUnit, netDays);
    setTried(true);
    setErrors(result.errors);
    if (!result.body) {
      setFocusError((n) => n + 1);
      return;
    }
    onSubmit(result.body);
  }

  const collectionOptions: SegmentOption<Collection["method"]>[] = [
    { value: "charge_automatically", label: "Charge a card", icon: "card" },
    { value: "send_invoice", label: `Send an invoice (net ${netDays})`, icon: "mail" },
  ];

  return (
    <form id={formId} ref={formRef} className="plan-form" onSubmit={submit} noValidate>
      {plan ? (
        <div className="strip info plan-notice">
          <Icon name="info" />
          <p>{EDIT_NOTICE}</p>
        </div>
      ) : null}

      <div className="field">
        <label htmlFor={`${ids}-name`}>Plan name</label>
        <input
          id={`${ids}-name`}
          className="input"
          value={form.name}
          maxLength={60}
          autoComplete="off"
          placeholder="Growth"
          onChange={(e) => update({ name: e.target.value })}
          aria-invalid={errors.name ? true : undefined}
          aria-describedby={`${ids}-name-err`}
        />
        <FieldError id={`${ids}-name-err`}>{errors.name}</FieldError>
      </div>

      {pickUnit ? (
        <div className="field">
          <span className="field-label" id={`${ids}-unit-label`}>
            Unit
          </span>
          <SegmentedControl<Unit | "">
            label="Unit"
            value={form.unit ?? ""}
            options={UNIT_OPTIONS}
            onChange={(next) => update({ unit: next || null })}
            className="unit-seg"
            describedBy={`${ids}-unit-help ${ids}-unit-err`}
            invalid={Boolean(errors.unit)}
          />
          <p className="help" id={`${ids}-unit-help`}>
            What you bill for. Every plan uses this unit and it can&apos;t be changed later. Tokens are priced per 1,000.
          </p>
          <FieldError id={`${ids}-unit-err`}>{errors.unit}</FieldError>
          {form.unit === "custom" ? (
            <div className="field unit-label">
              <label htmlFor={`${ids}-label`}>Unit name</label>
              <input
                id={`${ids}-label`}
                className="input"
                value={form.label}
                maxLength={30}
                autoComplete="off"
                placeholder="page"
                onChange={(e) => update({ label: e.target.value })}
                aria-invalid={errors.label ? true : undefined}
                aria-describedby={`${ids}-label-hint ${ids}-label-err`}
              />
              <p className="help" id={`${ids}-label-hint`}>
                Singular, e.g. page or document. Prices read “$0.050/page”.
              </p>
              <FieldError id={`${ids}-label-err`}>{errors.label}</FieldError>
            </div>
          ) : null}
        </div>
      ) : (
        <p className="plan-unit">
          <Icon name="layers" />
          <span>{`Priced in ${unit.plural}, per ${pricePer(unit)}.`}</span>
        </p>
      )}

      <div className="field">
        <label htmlFor={`${ids}-fee`}>Platform fee per month</label>
        <div className="control fee-control">
          <span className="lead" aria-hidden="true">
            $
          </span>
          <input
            id={`${ids}-fee`}
            className="input num"
            inputMode="decimal"
            autoComplete="off"
            placeholder="0"
            value={form.fee}
            onChange={(e) => update({ fee: e.target.value })}
            aria-invalid={errors.fee ? true : undefined}
            aria-describedby={`${ids}-fee-hint ${ids}-fee-err`}
          />
        </div>
        <p className="help" id={`${ids}-fee-hint`}>
          A flat monthly charge on top of usage. Leave blank for none.
        </p>
        <FieldError id={`${ids}-fee-err`}>{errors.fee}</FieldError>
      </div>

      {view ? (
        <TierEditor view={view} tiers={form.tiers} onChange={(tiers) => update({ tiers })} disabled={busy} showErrors={tried} />
      ) : (
        <p className="help tier-wait">Choose a unit to set tier prices.</p>
      )}

      <div className="field weighted">
        <label className="check">
          <input
            type="checkbox"
            checked={form.weighted}
            disabled={busy}
            onChange={(e) => update({ weighted: e.target.checked })}
          />{" "}
          Weight usage by cost
        </label>
        <p className="help">
          Each event is billed as the units that earn your target margin on its real cost, so an expensive call
          counts for more than a cheap one. Your price per unit stays the same.
        </p>
        {form.weighted ? (
          <>
            <label className="field-label" htmlFor={`${ids}-target`}>
              Target gross margin (%)
            </label>
            <input
              id={`${ids}-target`}
              className="input num"
              inputMode="numeric"
              value={form.target}
              disabled={busy}
              onChange={(e) => update({ target: e.target.value })}
              aria-invalid={errors.target ? true : undefined}
            />
            <p className="help">
              Example: an event costing you $0.01 at a {Number(form.target) || 60}% target is billed as the units
              worth ${(0.01 / (1 - (Number(form.target) || 60) / 100)).toFixed(4)} at your first-tier price.
            </p>
            <FieldError id={`${ids}-target-err`}>{errors.target}</FieldError>
          </>
        ) : null}
      </div>

      <div className="field collection">
        <span className="field-label">Customers pay by</span>
        <SegmentedControl<Collection["method"]>
          label="Customers pay by"
          value={form.method}
          options={collectionOptions}
          onChange={(method) => update({ method })}
          className="pay-seg"
        />
        <p className="help">
          {form.method === "send_invoice"
            ? `Stripe emails each invoice; the customer pays within ${netDays} days.`
            : "Stripe charges the card on file when each invoice is final."}
        </p>
      </div>

      <p className="field-err form-err" role="alert">
        {error ? (
          <>
            <Icon name="alert" />
            {error}
          </>
        ) : null}
      </p>
    </form>
  );
}

// --- screen -----------------------------------------------------------------------------------------------

type Editing = { plan: Plan | null } | null;

/**
 * S-Plans (self-serve spec §10): the company's plans — tiers in words, fee, collection and the Stripe ids linked to
 * its test-mode dashboard — plus New plan and Edit for finance admins of self-serve companies. Seeded workspaces
 * (Aurva) see the list only.
 */
export function PlansScreen() {
  const toast = useToast();
  const user = useCurrentUser();
  const tenant = user?.tenant;
  const selfServe = tenant?.source === "self_serve";
  const finance = isFinanceAdmin(user);
  const plans = usePoll(getPlans, PLANS_POLL_MS);
  const ids = useId();
  const gateId = `${ids}-gate`;
  const formId = `${ids}-form`;

  // The connection, fresh: `/auth/me` is read once per session, and a key connected since would not show there.
  const [connection, setConnection] = useState<StripeConnection | null | undefined>(undefined);
  useEffect(() => {
    if (!selfServe) return;
    let live = true;
    getStripeConnection()
      .then((c) => live && setConnection(c))
      .catch(() => live && setConnection(null));
    return () => {
      live = false;
    };
  }, [selfServe]);

  const [editing, setEditing] = useState<Editing>(null);
  const [busy, setBusy] = useState(false);
  const [saveErr, setSaveErr] = useState<string | null>(null);

  const list = plans.data;
  const count = list?.plans.length ?? 0;
  // `/plans` answers minutes until a unit is picked, so "picked" comes from the tenant — or from a plan existing.
  const unitPicked = Boolean(tenant?.usage_unit) || count > 0;
  const view = list ? unitView(list.unit, list.unit_label) : unitOf(user);
  const connected = connection ? connection.connected : Boolean(tenant?.stripe_connected);
  const accountId = (connection?.account_id ?? tenant?.stripe_account_id) || null;

  const editBlock = !finance ? FINANCE_ONLY : !connected ? CONNECT_FIRST : null;
  const createBlock = editBlock ?? (count >= MAX_PLANS ? TOO_MANY : null);

  function open(plan: Plan | null) {
    setSaveErr(null);
    setEditing({ plan });
  }
  function close() {
    if (!busy) setEditing(null);
  }

  async function save(body: PlanBody) {
    if (!editing || busy) return;
    const current = editing.plan;
    setBusy(true);
    setSaveErr(null);
    try {
      const saved = current ? await updatePlan(current.plan_key, body) : await createPlan(body);
      setEditing(null);
      toast.show(
        current
          ? { title: "Plan saved", body: `${saved.name} now bills with version ${saved.version} prices in Stripe.` }
          : { title: "Plan created", body: `${saved.name} is ready in your Stripe account.` },
      );
    } catch (err) {
      setSaveErr(saveError(err));
    } finally {
      setBusy(false);
      plans.refresh();
    }
  }

  const head = (
    <div className="page-head">
      <div>
        <h1>Plans</h1>
        <p>Usage tiers, a monthly platform fee and how customers pay. Each plan is a product with prices in Stripe.</p>
      </div>
      {selfServe ? (
        <div className="actions">
          <button
            type="button"
            className="btn btn-primary"
            aria-disabled={Boolean(createBlock) || undefined}
            aria-describedby={createBlock ? gateId : undefined}
            onClick={() => {
              if (!createBlock) open(null);
            }}
          >
            New plan
          </button>
        </div>
      ) : null}
    </div>
  );

  const gate = selfServe ? (
    createBlock ? (
      <p className="gate plans-gate" id={gateId}>
        <Icon name="lock" />
        {createBlock}
        {createBlock === CONNECT_FIRST ? (
          <>
            {" "}
            <Link href="/dashboard/onboarding">Open onboarding</Link>
          </>
        ) : null}
      </p>
    ) : null
  ) : user ? (
    <p className="gate plans-gate">
      <Icon name="info" />
      <span>
        {SEEDED_NOTE} <code>make stripe-bootstrap</code>.
      </span>
    </p>
  ) : null;

  let body: ReactNode;
  if (plans.loading) body = <PlansSkeleton />;
  else if (!list) {
    body = (
      <section className="card">
        <EmptyState tone="error" title="Can't load your plans">
          {plans.error?.message ? `${plans.error.message}. ` : ""}MarginPulse tries again every {RETRY_MS / 1000} seconds.
        </EmptyState>
      </section>
    );
  } else if (!list.plans.length) {
    body = (
      <section className="card">
        <EmptyState icon="layers" title="No plans yet">
          Pick a unit, set tier prices and a monthly fee. MarginPulse creates the plan in your Stripe account.
        </EmptyState>
      </section>
    );
  } else {
    body = (
      <ul className="plan-list">
        {list.plans.map((plan) => (
          <PlanCard
            key={plan.plan_key}
            plan={plan}
            view={view}
            accountId={accountId}
            edit={selfServe ? { blocked: Boolean(editBlock), describedBy: gateId, onEdit: () => open(plan) } : undefined}
          />
        ))}
      </ul>
    );
  }

  const editingPlan = editing?.plan ?? null;
  return (
    <>
      {head}
      {gate}
      {body}
      <Drawer
        open={editing != null}
        onClose={close}
        title={editingPlan ? `Edit ${editingPlan.name}` : "New plan"}
        subtitle={editingPlan ? `Version ${editingPlan.version} · ${editingPlan.plan_key}` : "Created in your Stripe account"}
        closeLabel="Close plan form"
        footer={
          <>
            <button
              type="submit"
              form={formId}
              className={`btn btn-primary${busy ? " is-loading" : ""}`}
              aria-disabled={busy || undefined}
            >
              {busy ? <Icon name="spinner" spin /> : null}
              {editingPlan ? "Save changes" : "Create plan"}
            </button>
            <button type="button" className="btn btn-secondary" onClick={close} aria-disabled={busy || undefined}>
              Cancel
            </button>
          </>
        }
      >
        {editing ? (
          <PlanForm
            key={editingPlan?.plan_key ?? "new"}
            formId={formId}
            plan={editingPlan}
            unit={unitPicked ? view : null}
            busy={busy}
            error={saveErr}
            onSubmit={save}
            onEdited={() => saveErr && setSaveErr(null)}
          />
        ) : null}
      </Drawer>
    </>
  );
}
