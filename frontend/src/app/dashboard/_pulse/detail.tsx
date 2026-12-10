"use client";

import Link from "next/link";

import "./pulse.css";
import { useCrumb } from "../../../components/AppShell";
import { COST_COMPONENTS, CostMixBar } from "../../../components/CostMixBar";
import { EmptyState } from "../../../components/EmptyState";
import { Icon } from "../../../components/Icon";
import { MarginBar } from "../../../components/MarginBar";
import { MathCard } from "../../../components/MathCard";
import { StatusPill } from "../../../components/StatusPill";
import { getMarginCustomer } from "../../../lib/api";
import { clock, day, dayYear, int, timeTitle, usd, usdPerMin } from "../../../lib/format";
import type { Deal, MarginDetail, MarginStatus } from "../../../lib/types";
import { RETRY_MS, usePoll } from "../../../lib/usePoll";
import { countryName, dealHref, duration, microsToCents, mixShares, mixTotal, planName, requestText } from "./model";
import { CountryTag } from "./overview";

/** Stripe test-mode dashboard page for a customer (the demo runs in a Stripe sandbox). */
export const stripeCustomerUrl = (id: string) => `https://dashboard.stripe.com/test/customers/${encodeURIComponent(id)}`;

const WHY: Record<MarginStatus, string> = {
  below_floor: "Why this customer is below floor",
  at_risk: "Why this customer is at risk",
  healthy: "Why this customer is healthy",
  no_usage: "No usage yet",
};

// --- sections ---------------------------------------------------------------------------------------------

function WhyCard({ detail, floorBps }: { detail: MarginDetail; floorBps: number }) {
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
          costMicrosPerMin={basis.micros_per_min}
          basis={basis}
          floorBps={floorBps}
          minPriceMicrosPerMin={detail.min_price_micros_per_min}
          priceMicrosPerMin={detail.price_micros_per_min}
          priceHint={detail.minutes ? "platform fee + tiers at this volume" : "no billable minutes yet"}
          marginBps={detail.margin_bps}
          status={detail.status}
        />
        {basis.source === "default" ? (
          <div className="strip info math-note">
            <Icon name="info" />
            <p>
              Not enough call history for {detail.name} ({int(basis.minutes)} min). Using your default cost of{" "}
              {usdPerMin(basis.micros_per_min)}/min.
            </p>
          </div>
        ) : null}
      </div>
    </section>
  );
}

/** The accessible table view of the cost-mix chart (UX spec S2). */
function CostCard({ detail }: { detail: MarginDetail }) {
  const mix = detail.cost_mix_micros_per_min;
  const total = mixTotal(mix);
  // Shares by largest remainder so they add up to the 100% in the Total row; the total cost per minute is the
  // API's own figure (each component is floor-divided on the server, so their sum can be a few micros lower).
  const shares = mixShares(mix);
  const totalMicros = detail.cost_micros_per_min ?? total;
  return (
    <section className="card" aria-labelledby="cost-title">
      <div className="card-head">
        <div>
          <h2 id="cost-title">Cost per minute</h2>
          <p>This period, by component</p>
        </div>
      </div>
      {detail.status === "no_usage" || total === 0 ? (
        <p className="card-body muted">Cost mix appears after the first call.</p>
      ) : (
        <>
          <div className="card-body cost-mix-one">
            <CostMixBar mix={mix} name={detail.name} />
          </div>
          <div className="table-wrap">
            <table className="dt ctable">
              <caption className="sr-only">Cost per minute by component for {detail.name}</caption>
              <thead>
                <tr>
                  <th scope="col">Component</th>
                  <th scope="col" className="r">$/min</th>
                  <th scope="col" className="r">Share</th>
                </tr>
              </thead>
              <tbody>
                {COST_COMPONENTS.map((k) => (
                  <tr key={k.key}>
                    <th scope="row">
                      <span className={`sw s${k.slot}`} aria-hidden="true" />
                      {k.label}
                    </th>
                    <td className="r num">{usdPerMin(mix[k.key])}</td>
                    <td className="r num">{shares[k.key]}%</td>
                  </tr>
                ))}
                <tr className="total">
                  <th scope="row">Total</th>
                  <td className="r num">
                    <strong>{usdPerMin(totalMicros)}</strong>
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

function RecentCalls({ detail }: { detail: MarginDetail }) {
  const calls = detail.recent_calls;
  return (
    <section className="card" aria-labelledby="calls-title">
      <div className="card-head">
        <div>
          <h2 id="calls-title">Recent calls ({calls.length})</h2>
          <p>call_id · started · duration · billable min · cost</p>
        </div>
      </div>
      {calls.length ? (
        <div className="table-wrap scroll-y" tabIndex={0} role="region" aria-labelledby="calls-title">
          <table className="dt">
            <caption className="sr-only">Recent calls for {detail.name}</caption>
            <thead>
              <tr>
                <th scope="col">call_id</th>
                <th scope="col">Started</th>
                <th scope="col" className="r">Duration</th>
                <th scope="col" className="r">Billable min</th>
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
                  <td className="r num">{duration(call.duration_seconds)}</td>
                  <td className="r num">{int(call.billable_minutes)}</td>
                  <td className="r num">{usd(microsToCents(call.cost_total_micros))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="card-body muted">No calls yet for this customer.</p>
      )}
    </section>
  );
}

function Actor({ deal }: { deal: Deal }) {
  if (deal.requester_kind === "agent") {
    return (
      <span className="actor agent">
        <Icon name="robot" />
        AI agent
      </span>
    );
  }
  if (deal.requester_kind === "api") {
    return (
      <span className="actor">
        <Icon name="plug" />
        API · {deal.requested_by}
      </span>
    );
  }
  const who = deal.requested_by.includes("@") ? `${deal.requested_by.split("@")[0]}@` : deal.requested_by;
  return (
    <span className="actor" title={deal.requested_by}>
      <Icon name="user" />
      {who}
    </span>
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
            <code title="Your reference for this contact center">{detail.external_ref}</code>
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
          <Link className={`btn ${below ? "btn-primary" : "btn-secondary"}`} href={dealHref(detail.end_customer_id, "reprice")}>
            Change plan
          </Link>
        </div>
      </div>
      <div className="cust">
        <div className="cust-grid">
          <WhyCard detail={detail} floorBps={policy.floor_bps} />
          <CostCard detail={detail} />
        </div>
        <div className="cust-grid">
          <RecentCalls detail={detail} />
          <DealHistory detail={detail} />
        </div>
      </div>
    </>
  );
}
