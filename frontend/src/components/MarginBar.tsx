import { pct, pctCompact } from "../lib/format";

/** Visible scale of the bullet bar, in basis points (−20% … 80%), matching the prototype. */
const LO = -2000;
const HI = 8000;
const pos = (bps: number) => ((Math.max(LO, Math.min(HI, bps)) - LO) / (HI - LO)) * 100;

type MarginBarProps = {
  marginBps: number | null;
  floorBps: number;
  size?: "md" | "lg";
  /** Print the floor value above its dashed marker (large bars). */
  labeled?: boolean;
  /** Print the margin to the right of the bar in text ink (table cells). */
  showValue?: boolean;
};

/**
 * Bullet bar (UX spec §6.2): neutral fill from the zero axis, dashed floor marker. State is never carried by
 * colour — that is the StatusPill's job. Text equivalent via `role="img"` + `aria-label`.
 */
export function MarginBar({ marginBps, floorBps, size = "md", labeled = false, showValue = false }: MarginBarProps) {
  const zero = pos(0);
  const floor = pos(floorBps);
  const label =
    marginBps == null
      ? `No margin yet, floor ${pctCompact(floorBps)}`
      : `Margin ${pct(marginBps)}, floor ${pctCompact(floorBps)}`;
  const x = marginBps == null ? null : pos(marginBps);
  const bar = (
    <div className={`mbar${size === "lg" ? " lg" : ""}`} role="img" aria-label={label}>
      <div className="mbar-track">
        {x != null ? (
          <span className="mbar-fill" style={{ left: `${Math.min(zero, x)}%`, width: `${Math.abs(x - zero)}%` }} />
        ) : null}
        <span className="mbar-zero" style={{ left: `${zero}%` }} />
        <span className="mbar-floor" style={{ left: `${floor}%` }}>
          {labeled ? <span className="mbar-floor-label">{pctCompact(floorBps)}</span> : null}
        </span>
      </div>
    </div>
  );
  if (!showValue) return bar;
  return (
    <div className="mcell">
      {bar}
      <span className="num mval" aria-hidden="true">
        {pct(marginBps)}
      </span>
    </div>
  );
}
