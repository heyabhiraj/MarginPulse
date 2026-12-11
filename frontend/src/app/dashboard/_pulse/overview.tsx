"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState, type MouseEvent, type ReactNode } from "react";

import "./pulse.css";
import { LiveIndicator } from "../../../components/AppShell";
import { CostMixBar, CostMixLegend, mixParts, partValue } from "../../../components/CostMixBar";
import { Icon } from "../../../components/Icon";
import { MarginBar } from "../../../components/MarginBar";
import { MetricTile, useFlashOnChange } from "../../../components/MetricTile";
import { StatusPill } from "../../../components/StatusPill";
import { clock, day, int, pct, pctCompact, periodLabel, timeTitle, usd, usdPerUnit } from "../../../lib/format";
import type { LatestCall, MarginList, MarginSnapshot } from "../../../lib/types";
import { MINUTES_VIEW, capitalUnit, pricePer, shortUnit, unitFromSpec, type UnitView } from "../../../lib/units";
import { PortalButton } from "./PortalButton";
import {
  DEFAULT_SORT,
  countryName,
  customerHref,
  firstDir,
  floorAlert,
  hasUsage,
  microsToCents,
  mixScale,
  mixTotal,
  planName,
  sortCustomers,
  totalUsd,
  type Sort,
  type SortKey,
} from "./model";

// --- small shared bits ------------------------------------------------------------------------------------

export function CountryTag({ code }: { code: string }) {
  return (
    <span className="tag" title={countryName(code)}>
      <span aria-hidden="true">{code}</span>
      <span className="sr-only">{countryName(code)}</span>
    </span>
  );
}

/** Soft 600 ms highlight when `value` changes (UX spec §10; off under reduced motion). */
export function Flash({ value, children, className }: { value: unknown; children: ReactNode; className?: string }) {
  const flash = useFlashOnChange(value);
  const cls = [className ?? "", flash ? "flash" : ""].filter(Boolean).join(" ");
  return <span className={cls || undefined}>{children}</span>;
}

// --- hero -------------------------------------------------------------------------------------------------

function Gauge({ marginBps, floorBps }: { marginBps: number | null; floorBps: number }) {
  const pos = (bps: number) => Math.max(0, Math.min(10_000, bps)) / 100;
  const label =
    marginBps == null
      ? `No margin yet; floor ${pctCompact(floorBps)}`
      : `Blended margin ${pct(marginBps)} against a ${pctCompact(floorBps)} floor`;
  return (
    <div className="gauge" role="img" aria-label={label}>
      <div className="gauge-track">
        {marginBps != null ? <span className="gauge-fill" style={{ width: `${pos(marginBps)}%` }} /> : null}
        <span className="gauge-floor" style={{ left: `${pos(floorBps)}%` }}>
          <span>floor {pctCompact(floorBps)}</span>
        </span>
        {marginBps != null ? <span className="gauge-dot" style={{ left: `${pos(marginBps)}%` }} /> : null}
      </div>
      <div className="gauge-scale" aria-hidden="true">
        <span>0%</span>
        <span>50%</span>
        <span>100%</span>
      </div>
    </div>
  );
}

type HeroProps = { data?: MarginList; withCalls: boolean; loading: boolean; error?: unknown; updatedAt?: number };

/** Gradient band: live state, period, blended margin against the floor (UX spec S1). */
export function Hero({ data, withCalls, loading, error, updatedAt }: HeroProps) {
  const t = data?.totals;
  const margin = withCalls ? (t?.margin_bps ?? null) : null;
  const flash = useFlashOnChange(margin);
  const period = data?.period;
  const view = unitFromSpec(data?.unit);
  let sub: ReactNode = view.unit === "minutes" ? "No calls this period yet" : "No usage this period yet";
  if (loading) sub = "Loading this period…";
  else if (!data) sub = "Waiting for MarginPulse to answer";
  else if (withCalls && t) {
    sub = (
      <>
        <Flash value={t.minutes}><b>{int(t.minutes)}</b></Flash> {shortUnit(view, t.minutes)} ·{" "}
        <Flash value={t.revenue_cents}><b>{totalUsd(t.revenue_cents, view)}</b></Flash> billed so far · cost{" "}
        <Flash value={t.cost_micros}><b>{totalUsd(microsToCents(t.cost_micros), view)}</b></Flash>
      </>
    );
  }
  return (
    <section className="hero" aria-labelledby="pulse-title">
      <span className="hero-shape a" aria-hidden="true" />
      <span className="hero-shape b" aria-hidden="true" />
      <span className="hero-shape c" aria-hidden="true" />
      <div className="hero-top">
        <h1 id="pulse-title">Margin Pulse</h1>
        <span className={`hero-live${error ? " paused" : ""}`}>
          <LiveIndicator updatedAt={updatedAt} error={error} />
          {period?.start != null && period?.end != null ? (
            <span className="hero-period">· Period {periodLabel(period.start, period.end)}</span>
          ) : null}
        </span>
      </div>
      <div className="hero-grid">
        <div>
          <p className="hero-label">Blended margin</p>
          <p className={`hero-value${flash ? " flash" : ""}`}>{pct(margin)}</p>
          <p className="hero-sub num">{sub}</p>
        </div>
        {data ? <Gauge marginBps={margin} floorBps={data.policy.floor_bps} /> : null}
      </div>
    </section>
  );
}

// --- alert strip ------------------------------------------------------------------------------------------

/** Below floor (critical, primary **Review →**) or, failing that, a quieter at-risk strip. */
export function FloorAlertStrip({ customers, floorBps }: { customers: MarginSnapshot[]; floorBps: number }) {
  const alert = floorAlert(customers, floorBps);
  if (!alert) return null;
  const crit = alert.tone === "crit";
  return (
    <div className={`strip ${alert.tone}`} role="group" aria-label={crit ? "Floor alert" : "At-risk notice"}>
      <Icon name={crit ? "alert" : "info"} />
      <p>
        <strong>{alert.customer.name}</strong>
        {alert.rest}
      </p>
      <Link className={`btn btn-sm ${crit ? "btn-primary" : "btn-ghost"}`} href={customerHref(alert.customer.end_customer_id)}>
        {crit ? "Review" : "View customer"}
        <Icon name="arrowR" />
      </Link>
    </div>
  );
}

// --- tiles ------------------------------------------------------------------------------------------------

export function PulseTiles({ data, loading }: { data?: MarginList; loading: boolean }) {
  if (loading || !data) {
    return (
      <div className="tiles">
        {[capitalUnit(unitFromSpec(data?.unit)), "Revenue (this period)", "Cost", "Below floor"].map((label) => (
          <MetricTile key={label} label={label} value="" loading />
        ))}
      </div>
    );
  }
  const { totals, customers, policy } = data;
  const view = unitFromSpec(data.unit);
  const below = totals.below_floor_count;
  return (
    <div className="tiles">
      <MetricTile
        label={capitalUnit(view)}
        icon={view.unit === "minutes" ? "phone" : "zap"}
        value={int(totals.minutes)}
        sub={`Billable ${view.plural} this period`}
      />
      <MetricTile
        label="Revenue (this period)"
        icon="receipt"
        value={totalUsd(totals.revenue_cents, view)}
        sub="Platform fees + usage tiers"
      />
      <MetricTile
        label="Cost"
        icon="layers"
        value={totalUsd(microsToCents(totals.cost_micros), view)}
        sub={view.unit === "minutes" ? "STT, LLM, TTS and telephony" : "Your usage costs"}
      />
      <MetricTile
        label="Below floor"
        icon={below ? "ban" : "checkCircle"}
        tone={below ? "crit" : undefined}
        value={`${below} of ${customers.length}`}
        sub={`Customers under ${pctCompact(policy.floor_bps)} margin`}
      />
    </div>
  );
}

// --- customers table --------------------------------------------------------------------------------------

const columns = (view: UnitView): { key: SortKey; label: string; cls?: string }[] => [
  { key: "name", label: "Customer" },
  { key: "plan", label: "Plan", cls: "col-sec" },
  { key: "minutes", label: capitalUnit(view), cls: "r" },
  { key: "price", label: `Price${view.suffix}`, cls: "r c-mid" },
  { key: "cost", label: `Cost${view.suffix}`, cls: "r col-sec" },
  { key: "margin", label: "Margin" },
  { key: "status", label: "Status" },
];

const TABLE_TITLE = "Customers — worst margin first";

export function CustomersTableSkeleton() {
  return (
    <section className="card" aria-busy="true" aria-labelledby="cust-title">
      <div className="card-head">
        <h2 id="cust-title">{TABLE_TITLE}</h2>
      </div>
      <span className="sr-only">Loading customers…</span>
      <div className="table-wrap" aria-hidden="true">
        <table className="dt">
          <tbody>
            {[0, 1, 2].map((i) => (
              <tr className="sk-row" key={i}>
                <td><span className="sk" style={{ width: 160, height: 14 }} /></td>
                <td><span className="sk" style={{ width: 80, height: 14 }} /></td>
                <td><span className="sk" style={{ width: 140, height: 10 }} /></td>
                <td><span className="sk" style={{ width: 90, height: 22, borderRadius: 999 }} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}


/** Worst-first sortable table; whole row clickable plus an explicit → link for keyboard users. */
export function CustomersTable({ customers, floorBps, view = MINUTES_VIEW }: { customers: MarginSnapshot[]; floorBps: number; view?: UnitView }) {
  // Minutes keep the bare `$0.125` under the "Price/min" header (as today); other units say what the price covers.
  const rate = (micros: number | null) =>
    micros == null ? "—" : `${usdPerUnit(micros, view.unit)}${view.unit === "minutes" ? "" : view.suffix}`;
  const router = useRouter();
  const [sort, setSort] = useState<Sort>(DEFAULT_SORT);
  const rows = useMemo(() => sortCustomers(customers, sort), [customers, sort]);
  const floor = pctCompact(floorBps);

  const choose = (key: SortKey) =>
    setSort((s) => (s.key === key ? { key, dir: s.dir === "asc" ? "desc" : "asc" } : { key, dir: firstDir(key) }));

  const openRow = (href: string) => (e: MouseEvent<HTMLTableRowElement>) => {
    if ((e.target as HTMLElement).closest("a,button")) return; // the link/button handles itself
    if (typeof window !== "undefined" && window.getSelection?.()?.toString()) return; // selecting text
    router.push(href);
  };

  return (
    <section className="card" aria-labelledby="cust-title">
      <div className="card-head">
        <div>
          <h2 id="cust-title">{TABLE_TITLE}</h2>
          <p>Click a row for the math behind each number.</p>
        </div>
        <span className="floor-key small">
          <i aria-hidden="true" />
          Dashed line = {floor} floor
        </span>
      </div>
      <div className="table-wrap">
        <table className="dt cards">
          <caption className="sr-only">
            Customers this period, sortable. Margin bars show margin against a {floor} floor; status is in the Status
            column.
          </caption>
          <thead>
            <tr>
              {columns(view).map((col) => {
                const active = sort.key === col.key;
                const ariaSort = active ? (sort.dir === "asc" ? "ascending" : "descending") : "none";
                return (
                  <th key={col.key} scope="col" className={col.cls} aria-sort={ariaSort}>
                    <button type="button" className="sort-btn" onClick={() => choose(col.key)}>
                      {col.label}
                      <Icon name={active ? (sort.dir === "asc" ? "chevU" : "chevD") : "sort"} />
                    </button>
                  </th>
                );
              })}
              <th scope="col">
                <span className="sr-only">Open</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => {
              const href = customerHref(c.end_customer_id);
              return (
                <tr key={c.end_customer_id} data-href={href} onClick={openRow(href)}>
                  <th scope="row" className="c-name">
                    <span className="cust-cell">
                      <span className="cust-name">{c.name}</span>
                      <CountryTag code={c.country} />
                    </span>
                  </th>
                  <td className="col-sec c-hide">{planName(c.plan_key)}</td>
                  <td className="r num c-hide">
                    <Flash value={c.minutes}>{int(c.minutes)}</Flash>
                  </td>
                  <td className="r num c-hide c-mid">{rate(c.price_micros_per_min)}</td>
                  <td className="r num col-sec c-hide">{rate(c.cost_micros_per_min)}</td>
                  <td className="c-margin">
                    <MarginBar marginBps={c.margin_bps} floorBps={floorBps} showValue />
                  </td>
                  <td className="c-status">
                    <StatusPill status={c.status} />
                  </td>
                  <td className="r c-go">
                    <PortalButton endCustomerId={c.end_customer_id} forName={c.name} small />
                    <Link className="icon-btn sm" href={href} aria-label={`Open ${c.name}`}>
                      <Icon name="chevR" />
                    </Link>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// --- cost mix ---------------------------------------------------------------------------------------------

export function CostMixPanel({ customers, view = MINUTES_VIEW }: { customers: MarginSnapshot[]; view?: UnitView }) {
  const [asTable, setAsTable] = useState(false);
  const list = customers
    .filter(hasUsage)
    .sort((a, b) => mixTotal(b.cost_mix_micros_per_min) - mixTotal(a.cost_mix_micros_per_min));
  const scale = mixScale(Math.max(0, ...list.map((c) => mixTotal(c.cost_mix_micros_per_min))));
  const ticks = [0, 1, 2, 3, 4].map((i) => (i === 0 ? "$0" : usdPerUnit((scale * i) / 4, view.unit)));
  const parts = mixParts(list.map((c) => c.cost_mix_micros_per_min), view);
  const per = pricePer(view);

  let body: ReactNode;
  if (!list.length) body = <p className="card-body muted">Cost mix appears after the first {view.unit === "minutes" ? "call" : "usage event"}.</p>;
  else if (asTable) {
    body = (
      <div className="table-wrap">
        <table className="dt">
          <caption className="sr-only">Cost per {per} by component, this period</caption>
          <thead>
            <tr>
              <th scope="col">Customer</th>
              {parts.map((k) => (
                <th key={k.key} scope="col" className="r">{k.label}</th>
              ))}
              <th scope="col" className="r">Total</th>
            </tr>
          </thead>
          <tbody>
            {list.map((c) => (
              <tr key={c.end_customer_id}>
                <th scope="row">{c.name}</th>
                {parts.map((k) => (
                  <td key={k.key} className="r num">{usdPerUnit(partValue(c.cost_mix_micros_per_min, k, parts), view.unit)}</td>
                ))}
                <td className="r num">
                  <strong>{usdPerUnit(mixTotal(c.cost_mix_micros_per_min), view.unit)}</strong>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  } else {
    body = (
      <div className="card-body">
        <div className="mix">
          {list.map((c) => (
            <div className="mix-row" key={c.end_customer_id}>
              <span className="mix-name" title={c.name} aria-hidden="true">{c.name}</span>
              <CostMixBar mix={c.cost_mix_micros_per_min} name={c.name} view={view} scaleMicros={scale} legend={false} />
              <span className="mix-total num" aria-hidden="true">{usdPerUnit(mixTotal(c.cost_mix_micros_per_min), view.unit)}</span>
            </div>
          ))}
          <div className="mix-axis" aria-hidden="true">
            <span />
            <span className="ticks">
              {ticks.map((t) => (
                <span key={t}>{t}</span>
              ))}
            </span>
            <span />
          </div>
        </div>
        <div className="mix-foot">
          <CostMixLegend mixes={list.map((c) => c.cost_mix_micros_per_min)} view={view} />
          <span className="small muted">Hover or focus a bar for values</span>
        </div>
      </div>
    );
  }

  return (
    <section className="card" aria-labelledby="mix-title">
      <div className="card-head">
        <div>
          <h2 id="mix-title">Cost per {per} by component</h2>
          <p>This period, per billable {per}</p>
        </div>
        {list.length ? (
          <button type="button" className="btn btn-ghost btn-sm" aria-pressed={asTable} onClick={() => setAsTable((v) => !v)}>
            <Icon name={asTable ? "layers" : "table"} />
            {asTable ? "Chart view" : "Table view"}
          </button>
        ) : null}
      </div>
      {body}
    </section>
  );
}

// --- latest calls -----------------------------------------------------------------------------------------

export function LatestCalls({ calls, view = MINUTES_VIEW }: { calls: LatestCall[]; view?: UnitView }) {
  const isMin = view.unit === "minutes";
  return (
    <section className="card" aria-labelledby="tick-title">
      <div className="card-head">
        <div>
          <h2 id="tick-title">{isMin ? "Latest calls" : "Latest usage"}</h2>
          <p>{isMin ? "Most recent call records" : "Most recent usage records"}</p>
        </div>
      </div>
      {calls.length ? (
        <ol className="ticker" aria-label={`${isMin ? "Latest calls" : "Latest usage"}, newest first`}>
          {calls.map((call) => (
            <li key={`${call.call_id}-${call.started_at}`}>
              <time dateTime={call.started_at} title={timeTitle(call.started_at)}>
                {day(call.started_at)} · {clock(call.started_at)}
              </time>
              <span className="t-cust">{call.customer ?? "—"}</span>
              <span className="num r">
                {int(call.billable_minutes)}
                {view.unit === "minutes" ? (
                  <>
                    <span aria-hidden="true">m</span>
                    <span className="sr-only"> min</span>
                  </>
                ) : (
                  <span> {call.billable_minutes === 1 ? view.singular : view.plural}</span>
                )}
              </span>
              <span className="num r">{usd(microsToCents(call.cost_total_micros))}</span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="card-body muted">{isMin ? "No call records yet." : "No usage records yet."}</p>
      )}
    </section>
  );
}
