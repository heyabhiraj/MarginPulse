import type { ReactNode } from "react";

import { Icon } from "./Icon";
import { StatusPill, type Status } from "./StatusPill";
import { int, pct, pctCompact, usdPerUnit } from "../lib/format";
import type { CostBasis } from "../lib/types";
import { MINUTES_VIEW, shortUnit, type UnitView } from "../lib/units";

type MathCardProps = {
  /** The company's unit (default minutes): prices read `$0.012/1K tokens`, quantities `… billable tokens`. */
  view?: UnitView;
  /** Cost basis C in micros/min. */
  costMicrosPerMin: number;
  /** Where C came from; drives the hint "trailing 30 days · 40,120 billable min" or "default cost". */
  basis?: Pick<CostBasis, "source" | "minutes">;
  floorBps: number;
  /** P_min in micros/min. */
  minPriceMicrosPerMin: number;
  /** What the customer pays per minute (now, or after the proposed change). */
  priceMicrosPerMin: number | null;
  /** "You charge" (S2) · "Price after discount" / "Price after change" (S3). */
  priceLabel?: string;
  priceHint?: ReactNode;
  marginBps: number | null;
  marginHint?: ReactNode;
  /** Verdict pill next to the margin. */
  status?: Status;
  /** Optional source line under the rows. */
  source?: ReactNode;
};

/**
 * "Show the math, then the verdict" (UX spec §6.2): Cost basis · Floor · Lowest price · You charge · Margin.
 * Shared by Customer detail (S2) and Deal Desk (S3) so both say the same thing the same way.
 */
export function MathCard({
  view = MINUTES_VIEW,
  costMicrosPerMin,
  basis,
  floorBps,
  minPriceMicrosPerMin,
  priceMicrosPerMin,
  priceLabel = "You charge",
  priceHint,
  marginBps,
  marginHint,
  status,
  source,
}: MathCardProps) {
  const basisHint = basis
    ? basis.source === "trailing_30d"
      ? `trailing 30 days · ${int(basis.minutes)} billable ${shortUnit(view, basis.minutes)}`
      : `default cost (not enough ${view.unit === "minutes" ? "call" : "usage"} history)`
    : undefined;
  const money = (micros: number) => `${usdPerUnit(micros, view.unit)}${view.suffix}`;
  const rows: { label: string; value: ReactNode; hint?: ReactNode; total?: boolean }[] = [
    { label: "Cost basis", value: money(costMicrosPerMin), hint: basisHint },
    { label: "Floor", value: pctCompact(floorBps), hint: "your policy" },
    { label: "Lowest price", value: money(minPriceMicrosPerMin), hint: "= cost ÷ (1 − floor)" },
    {
      label: priceLabel,
      value: priceMicrosPerMin == null ? "—" : money(priceMicrosPerMin),
      hint: priceHint,
    },
    {
      label: "Margin",
      value: (
        <>
          {pct(marginBps)}
          {status ? <StatusPill status={status} /> : null}
        </>
      ),
      hint: marginHint,
      total: true,
    },
  ];
  return (
    <>
      <dl className="math">
        {rows.map((row) => (
          <div key={row.label} className={row.total ? "m-total" : undefined}>
            <dt>{row.label}</dt>
            <dd>{row.value}</dd>
            {row.hint ? <dd className="hint">{row.hint}</dd> : null}
          </div>
        ))}
      </dl>
      {source ? (
        <p className="math-src">
          <Icon name="info" />
          <span>{source}</span>
        </p>
      ) : null}
    </>
  );
}
