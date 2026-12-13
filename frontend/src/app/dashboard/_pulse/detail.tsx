"use client";

import Link from "next/link";

import "./pulse.css";
import { Actor } from "../../../components/Actor";
import { useCrumb } from "../../../components/AppShell";
import { CostMixBar, mixParts, partValue } from "../../../components/CostMixBar";
import { EmptyState } from "../../../components/EmptyState";
import { Icon } from "../../../components/Icon";
import { MarginBar } from "../../../components/MarginBar";
import { MathCard } from "../../../components/MathCard";
import { StatusPill } from "../../../components/StatusPill";
import { getMarginCustomer, getPlans } from "../../../lib/api";
import { clock, day, dayYear, int, timeTitle, usd, usdPerUnit } from "../../../lib/format";
import type { MarginDetail, MarginStatus } from "../../../lib/types";
import { pricePer, quantity, shortUnit, unitFromSpec, type UnitView } from "../../../lib/units";
import { RETRY_MS, usePoll } from "../../../lib/usePoll";
import { countryName, dealHref, duration, microsToCents, mixShares, mixTotal, planName, requestText } from "./model";
import { UsageAlertButton } from "./alerts";
import { ExplainCard } from "./explain";
import { CountryTag } from "./overview";
import { PortalButton } from "./PortalButton";

/** Stripe test-mode dashboard page for a customer (the demo runs in a Stripe sandbox). */
export const stripeCustomerUrl = (id: string) => `https://dashboard.stripe.com/test/customers/${encodeURIComponent(id)}`;

const WHY: Record<MarginStatus, string> = {
  below_floor: "Why this customer is below floor",
  at_risk: "Why this customer is at risk",
  healthy: "Why this customer is healthy",
  no_usage: "No usage yet",
};

// --- sections ---------------------------------------------------------------------------------------------

function WhyCard({ detail, floorBps, view }: { detail: MarginDetail; floorBps: number; view: UnitView }) {
  const { basis } = detail;
  return (
    <section className="card" aria-labelledby="why-title">
      <div className="card-head">
        <h2 id="why-title">{WHY[detail.status]}</h2>
        <StatusPill status={detail.status} size="lg" />
      </div>
      <div className="card-body">
        <div className="math-bar">
          <MarginBar marginBps={detail.margin_bps} floorBps={floorBps} size="lg" labeled />
        </div>
        <MathCard
          view={view}
          costMicrosPerMin={basis.micros_per_min}
          basis={basis}
          floorBps={floorBps}
          minPriceMicrosPerMin={detail.min_price_micros_per_min}
          priceMicrosPerMin={detail.price_micros_per_min}
          priceHint={detail.minutes ? "platform fee + tiers at this volume" : `no billable ${view.plural} yet`}
          marginBps={detail.margin_bps}
          status={detail.status}
        />
        {basis.source === "default" ? (
          <div className="strip info math-note">
            <Icon name="info" />
            <p>
              Not enough {view.unit === "minutes" ? "call" : "usage"} history for {detail.name} ({int(basis.minutes)} {shortUnit(view, basis.minutes)}). Using your default cost of{" "}
              {usdPerUnit(basis.micros_per_min, view.unit)}{view.suffix}.
            </p>
          </div>
        ) : null}
      </div>
    </section>
  );
}

/** The accessible table view of the cost-mix chart (UX spec S2). */
function CostCard({ detail, view }: { detail: MarginDetail; view: UnitView }) {
  const per = pricePer(view);
  const mix = detail.cost_mix_micros_per_min;
  const total = mixTotal(mix);
  // Shares by largest remainder so they add up to the 100% in the Total row; the total cost per minute is the
  // API's own figure (each component is floor-divided on the server, so their sum can be a few micros lower).
  const shares = mixShares(mix, view);
  const totalMicros = detail.cost_micros_per_min ?? total;
  const parts = mixParts(mix, view);
  return (
    <section className="card" aria-labelledby="cost-title">
      <div className="card-head">
        <div>
          <h2 id="cost-title">Cost per {per}</h2>
          <p>This period, by component</p>
        </div>
      </div>
      {detail.status === "no_usage" || total === 0 ? (
        <p className="card-body muted">Cost mix appears after the first {view.unit === "minutes" ? "call" : "usage event"}.</p>
      ) : (
        <>
          <div className="card-body cost-mix-one">
            <CostMixBar mix={mix} name={detail.name} view={view} />
          </div>
          <div className="table-wrap">
            <table className="dt ctable">
              <caption className="sr-only">Cost per {per} by component for {detail.name}</caption>
              <thead>
                <tr>
                  <th scope="col">Component</th>
                  <th scope="col" className="r">${view.suffix}</th>
                  <th scope="col" className="r">Share</th>
                </tr>
              </thead>
              <tbody>
                {parts.map((k) => (
                  <tr key={k.key}>
                    <th scope="row">
                      <span className={`sw s${k.slot}`} aria-hidden="true" />
                      {k.label}
                    </th>
                    <td className="r num">{usdPerUnit(partValue(mix, k, parts), view.unit)}</td>
                    <td className="r num">{shares[k.key]}%</td>
                  </tr>
                ))}
                <tr className="total">
                  <th scope="row">Total</th>
                  <td className="r num">
                    <strong>{usdPerUnit(totalMicros, view.unit)}</strong>
                  </td>
                  <td className="r num">100%</td>
                </tr>
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

function RecentCalls({ detail, view }: { detail: MarginDetail; view: UnitView }) {
  const calls = detail.recent_calls;
  const isMin = view.unit === "minutes";
  const noun = isMin ? "calls" : "usage";
  return (
    <section className="card" aria-labelledby="calls-title">
      <div className="card-head">
        <div>
          <h2 id="calls-title">Recent {noun} ({calls.length})</h2>
          <p>{isMin ? `call_id · started · duration · billable ${shortUnit(view)} · cost` : `id · started · billable ${shortUnit(view)} · cost`}</p>
        </div>
      </div>
      {calls.length ? (
        <div className="table-wrap scroll-y" tabIndex={0} role="region" aria-labelledby="calls-title">
          <table className="dt">
            <caption className="sr-only">Recent {noun} for {detail.name}</caption>
            <thead>
              <tr>
                <th scope="col">{isMin ? "call_id" : "id"}</th>
                <th scope="col">Started</th>
                {isMin ? <th scope="col" className="r">Duration</th> : null}
                <th scope="col" className="r">Billable {shortUnit(view)}</th>
                <th scope="col" className="r">Cost</th>
              </tr>
            </thead>
            <tbody>
              {calls.map((call) => (
                <tr key={`${call.call_id}-${call.started_at}`}>
                  <td>
                    <code>{call.call_id}</code>
                  </td>
                  <td>
                    <time dateTime={call.started_at} title={timeTitle(call.started_at)}>
                      {day(call.started_at)} · {clock(call.started_at)}
                    </time>
                  </td>
                  {isMin ? <td className="r num">{duration(call.duration_seconds)}</td> : null}
                  <td className="r num">{isMin ? int(call.billable_minutes) : quantity(call.billable_minutes, view)}</td>
                  <td className="r num">{usd(microsToCents(call.cost_total_micros))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="card-body muted">{isMin ? "No calls yet for this customer." : "No usage yet for this customer."}</p>
      )}
    </section>
  );
}

function DealHistory({ detail }: { detail: MarginDetail }) {
  const deals = detail.deals;
  return (
    <section className="card" aria-labelledby="hist-title">
      <div className="card-head">
        <h2 id="hist-title">Deal history</h2>
        <Link className="btn btn-ghost btn-sm" href={dealHref(detail.end_customer_id)}>
          Open Deal Desk
        </Link>
      </div>
      {deals.length ? (
        <ul className="hist" aria-label="Deal history">
          {deals.map((deal) => {
            const scheduled = deal.kind === "reprice" && deal.status === "applied" && deal.effective_at != null;
            return (
              <li key={deal.id}>
                <time dateTime={deal.created_at} title={timeTitle(deal.created_at)}>
                  {day(deal.created_at)}
                </time>
                <div>
                  <div className="h-main">
                    <strong>{requestText(deal)}</strong>
                    <StatusPill
                      status={deal.status}
                      label={scheduled ? `Scheduled ${day(deal.effective_at!)}` : undefined}
                    />
                  </div>
                  <p className="h-sub">
                    <Actor deal={deal} />
                    {deal.stripe_object_id ? (
                      <>
                        {" · "}
                        <code>{deal.stripe_object_id}</code>
                      </>
                    ) : null}
                    {scheduled && deal.notice_due_at != null ? <> · notice due {dayYear(deal.notice_due_at)}</> : null}
                  </p>
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="card-body muted">No discount or plan requests yet.</p>
      )}
    </section>
  );
}

function DetailSkeleton() {
  return (
    <div className="cust" aria-busy="true">
      <span className="sr-only">Loading customer…</span>
      <div className="cust-grid" aria-hidden="true">
        {[0, 1].map((i) => (
          <div className="card sk-card" key={i}>
            <span className="sk" style={{ width: "50%", height: 16 }} />
            {[0, 1, 2, 3, 4].map((j) => (
              <span key={j} className="sk" style={{ width: `${80 - j * 8}%`, height: 14, marginTop: 16 }} />
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

// --- page body --------------------------------------------------------------------------------------------

const backLink = (
  <Link className="back" href="/dashboard">
    <Icon name="arrowL" />
    Margin Pulse
  </Link>
);
/** One h1 per page (UX spec §8) even before the customer's name is known. */
const placeholderTitle = <h1 className="sr-only">Customer detail</h1>;

/**
 * "Change plan": a plan change needs somewhere to go, so a self-serve company (one that reports its unit) with fewer
 * than two plans doesn't get the link. Aurva keeps it without asking for plans.
 */
function ChangePlanLink({ endCustomerId, below, checkPlans }: { endCustomerId: string; below: boolean; checkPlans: boolean }) {
  return checkPlans ? <CheckedChangePlan endCustomerId={endCustomerId} below={below} /> : <PlanLink endCustomerId={endCustomerId} below={below} />;
}

function CheckedChangePlan({ endCustomerId, below }: { endCustomerId: string; below: boolean }) {
  const plans = usePoll(getPlans, 60_000);
  if (plans.loading || (plans.data && plans.data.plans.length < 2)) return null;
  return <PlanLink endCustomerId={endCustomerId} below={below} />;
}

const PlanLink = ({ endCustomerId, below }: { endCustomerId: string; below: boolean }) => (
  <Link className={`btn ${below ? "btn-primary" : "btn-secondary"}`} href={dealHref(endCustomerId, "reprice")}>
    Change plan
  </Link>
);

/** S2 — Customer detail: the math behind one customer's margin, its costs, calls and deals. */
export function CustomerDetail({ id }: { id: string }) {
  // R-44: one request per poll — the detail payload carries the policy (floor) itself.
  const { data, error, loading } = usePoll(() => getMarginCustomer(id));
  const notFound = error?.status === 404;
  useCrumb(notFound ? "Customer not found" : data?.name);

  if (notFound) {
    return (
      <>
        {placeholderTitle}
        <section className="card">
          <EmptyState
            icon="search"
            title="Customer not found"
            actions={
              <Link className="btn btn-primary" href="/dashboard">
                Back to Margin Pulse
              </Link>
            }
          >
            This customer isn&apos;t in your workspace. It may have been removed.
          </EmptyState>
        </section>
      </>
    );
  }
  if (loading) {
    return (
      <>
        {placeholderTitle}
        {backLink}
        <DetailSkeleton />
      </>
    );
  }
  if (!data) {
    return (
      <>
        {placeholderTitle}
        {backLink}
        <section className="card">
          <EmptyState icon="alert" title="Can't load this customer">
            {error?.message ? `${error.message}. ` : ""}MarginPulse tries again every {RETRY_MS / 1000} seconds.
          </EmptyState>
        </section>
      </>
    );
  }

  const detail = data;
  const view = unitFromSpec(detail.unit);
  const { policy } = detail;
  const below = detail.status === "below_floor";
  const stripeId = detail.stripe_customer_id;
  return (
    <>
      {backLink}
      <div className="page-head">
        <div>
          <div className="title-row">
            <h1>{detail.name}</h1>
            <CountryTag code={detail.country} />
          </div>
          <p className="meta">
            <span>{countryName(detail.country)}</span>
            <span className="sep" aria-hidden="true">·</span>
            <span>{planName(detail.plan_key)} plan</span>
            <span className="sep" aria-hidden="true">·</span>
            <code title={`Your reference for this ${view.unit === "minutes" ? "contact center" : "customer"}`}>{detail.external_ref}</code>
            {stripeId ? (
              <>
                <span className="sep" aria-hidden="true">·</span>
                <a
                  className="stripe-link"
                  href={stripeCustomerUrl(stripeId)}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={stripeId}
                >
                  <code>{stripeId.length > 12 ? `${stripeId.slice(0, 8)}…` : stripeId}</code>
                  <Icon name="external" />
                  <span className="sr-only">(opens Stripe)</span>
                </a>
              </>
            ) : null}
            {error ? (
              <>
                <span className="sep" aria-hidden="true">·</span>
                <span className="paused-note">
                  <Icon name="pause" />
                  Paused — retrying in {RETRY_MS / 1000}s
                </span>
              </>
            ) : null}
          </p>
        </div>
        <div className="actions">
          <Link className={`btn ${below ? "btn-secondary" : "btn-primary"}`} href={dealHref(detail.end_customer_id, "discount")}>
            Request discount
          </Link>
          <ChangePlanLink endCustomerId={detail.end_customer_id} below={below} checkPlans={detail.unit != null && detail.unit.unit !== "minutes"} />
          <PortalButton endCustomerId={detail.end_customer_id} />
          <UsageAlertButton endCustomerId={detail.end_customer_id} name={detail.name} view={view} />
        </div>
      </div>
      <div className="cust">
        {detail.status !== "no_usage" ? <ExplainCard customerId={detail.end_customer_id} /> : null}
        <div className="cust-grid">
          <WhyCard detail={detail} floorBps={policy.floor_bps} view={view} />
          <CostCard detail={detail} view={view} />
        </div>
        <div className="cust-grid">
          <RecentCalls detail={detail} view={view} />
          <DealHistory detail={detail} />
        </div>
      </div>
    </>
  );
}
