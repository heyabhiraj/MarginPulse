"use client";

import Link from "next/link";

import { COST_COMPONENTS } from "../../../components/CostMixBar";
import { usdPerUnit } from "../../../lib/format";
import { PRICING_MODELS } from "../../../lib/pricingModels";
import type { MarginSnapshot } from "../../../lib/types";
import { MINUTES_VIEW, pricePer, type UnitView } from "../../../lib/units";
import { hasUsage, mixTotal } from "./model";

const labelOf = (key: string) => COST_COMPONENTS.find((c) => c.key === key)?.label ?? key;

/**
 * "Why costs differ": the cheapest and the costliest customer to serve this period, how far apart they are and
 * which cost component explains most of the gap. Shown only when the gap is real (at least 20%).
 */
export function CostSpreadCard({ customers, view = MINUTES_VIEW }: { customers: MarginSnapshot[]; view?: UnitView }) {
  const served = customers.filter((c) => hasUsage(c) && mixTotal(c.cost_mix_micros_per_min) > 0);
  if (served.length < 2) return null;
  const byCost = [...served].sort((a, b) => mixTotal(a.cost_mix_micros_per_min) - mixTotal(b.cost_mix_micros_per_min));
  const cheap = byCost[0];
  const dear = byCost[byCost.length - 1];
  const cheapCost = mixTotal(cheap.cost_mix_micros_per_min);
  const dearCost = mixTotal(dear.cost_mix_micros_per_min);
  const ratio = dearCost / cheapCost;
  if (ratio < 1.2) return null;

  const keys = new Set([...Object.keys(cheap.cost_mix_micros_per_min), ...Object.keys(dear.cost_mix_micros_per_min)]);
  let driver = "";
  let gap = 0;
  keys.forEach((key) => {
    const diff = (dear.cost_mix_micros_per_min[key] ?? 0) - (cheap.cost_mix_micros_per_min[key] ?? 0);
    if (diff > gap) {
      gap = diff;
      driver = key;
    }
  });
  const per = pricePer(view);
  const money = (micros: number) => usdPerUnit(micros, view.unit);

  return (
    <section className="card spread-card" aria-labelledby="spread-title">
      <div className="card-head">
        <div>
          <h2 id="spread-title">Why costs differ between customers</h2>
          <p className="small muted">A flat price per {per} can&apos;t be right for all of them.</p>
        </div>
        <span className="chip">{ratio.toFixed(1)}× apart</span>
      </div>
      <div className="card-body">
        <div className="spread-pair">
          <div>
            <span className="small muted">Costs least to serve</span>
            <strong>{cheap.name}</strong>
            <span>{money(cheapCost)} per {per}</span>
          </div>
          <div className={dear.status === "below_floor" ? "spread-bad" : undefined}>
            <span className="small muted">Costs most to serve</span>
            <strong>{dear.name}</strong>
            <span>{money(dearCost)} per {per}</span>
          </div>
        </div>
        <p>
          {driver ? (
            <>
              Most of the gap is <strong>{labelOf(driver)}</strong>: {money(dear.cost_mix_micros_per_min[driver] ?? 0)} for {dear.name} against{" "}
              {money(cheap.cost_mix_micros_per_min[driver] ?? 0)} for {cheap.name}.{" "}
            </>
          ) : null}
          {dear.status === "below_floor" ? `That is why ${dear.name} is below your margin floor.` : "Both can look fine on a flat price until the costly one grows."}
        </p>
        <div className="weighted-box">
          <div>
            <strong>Fix it with cost-weighted billing</strong>
            <p className="small muted">
              Instead of billing every {view.unit === "minutes" ? "minute" : per} the same, MarginPulse reports each event to Stripe as the
              units that earn your target margin on its real cost. Your price list stays the same.
            </p>
          </div>
          <div className="weighted-demo" aria-label="Cost-weighted example">
            <span>
              {cheap.name}: <strong>1.0×</strong> per {per}
            </span>
            <span>
              {dear.name}: <strong>{ratio.toFixed(1)}×</strong> per {per}
            </span>
          </div>
          <Link className="btn" href="/dashboard/plans">
            Turn it on in Plans
          </Link>
        </div>
        <details className="spread-models">
          <summary>Four ways to price around it</summary>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Model</th>
                  <th>How it works</th>
                  <th>Best for</th>
                </tr>
              </thead>
              <tbody>
                {PRICING_MODELS.map((m) => (
                  <tr key={m.name}>
                    <td>
                      <strong>{m.name}</strong>
                    </td>
                    <td>{m.how}</td>
                    <td>{m.fit}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="small muted">
            MarginPulse flags the problem and checks every deal against it; you can set tiers and a platform fee under{" "}
            <Link href="/dashboard/plans">Plans</Link>.
          </p>
        </details>
      </div>
    </section>
  );
}
