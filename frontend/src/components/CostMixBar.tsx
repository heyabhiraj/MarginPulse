import { usdPerMin } from "../lib/format";
import type { CostComponent, CostMix } from "../lib/types";

/** Validated categorical slots (UX spec §6.1) — data series never carry state. */
export const COST_COMPONENTS: { key: CostComponent; label: string; slot: 1 | 2 | 3 | 4 }[] = [
  { key: "stt", label: "STT", slot: 1 },
  { key: "llm", label: "LLM", slot: 2 },
  { key: "tts", label: "TTS", slot: 3 },
  { key: "telephony", label: "Telephony", slot: 4 },
];

const total = (mix: CostMix) => COST_COMPONENTS.reduce((sum, c) => sum + (mix[c.key] ?? 0), 0);
const share = (value: number, sum: number) => (sum > 0 ? Math.round((value / sum) * 100) : 0);

/** `Bluefin Health cost $0.125/min: STT $0.010/min (8%), LLM …` — the bar's text equivalent. */
export function costMixLabel(mix: CostMix, name?: string): string {
  const sum = total(mix);
  const parts = COST_COMPONENTS.map(
    (c) => `${c.label} ${usdPerMin(mix[c.key] ?? 0)}/min (${share(mix[c.key] ?? 0, sum)}%)`,
  ).join(", ");
  return `${name ? `${name} cost` : "Cost"} ${usdPerMin(sum)}/min: ${parts}`;
}

/** Legend `STT · LLM · TTS · Telephony`, always shown with the chart (once per chart group). */
export function CostMixLegend() {
  return (
    <ul className="legend" aria-label="Cost components">
      {COST_COMPONENTS.map((c) => (
        <li key={c.key}>
          <span className={`sw s${c.slot}`} aria-hidden="true" />
          {c.label}
        </li>
      ))}
    </ul>
  );
}

type CostMixBarProps = {
  /** Micros per billable minute, by component. */
  mix: CostMix;
  /** Customer name for the accessible label. */
  name?: string;
  /**
   * Micros per minute that span the full width; use one shared scale to compare customers on one axis.
   * Defaults to this bar's own total (a 100% stacked bar).
   */
  scaleMicros?: number;
  /** Show the legend under the bar (default true). Turn off when a group of bars shares one legend. */
  legend?: boolean;
  size?: "md" | "sm";
};

/**
 * Horizontal stacked bar, 4 slots, 2px surface gaps, rounded outer ends (UX spec §6.2). Each segment has a
 * hover tooltip `LLM · $0.055/min · 44%`; the focusable bar carries the full text equivalent.
 */
export function CostMixBar({ mix, name, scaleMicros, legend = true, size = "md" }: CostMixBarProps) {
  const sum = total(mix);
  const scale = scaleMicros && scaleMicros > 0 ? scaleMicros : sum;
  const segments = COST_COMPONENTS.filter((c) => (mix[c.key] ?? 0) > 0);
  return (
    <div className="costmix">
      <div
        className={`mix-bar${size === "sm" ? " sm" : ""}`}
        role="img"
        tabIndex={0}
        aria-label={costMixLabel(mix, name)}
        data-tip={COST_COMPONENTS.map((c) => `${c.label} ${usdPerMin(mix[c.key] ?? 0)}`).join(" · ")}
      >
        {segments.map((c) => (
          <span
            key={c.key}
            className={`mseg s${c.slot}`}
            style={{ width: `${scale > 0 ? ((mix[c.key] ?? 0) / scale) * 100 : 0}%` }}
            data-tip={`${c.label} · ${usdPerMin(mix[c.key] ?? 0)}/min · ${share(mix[c.key] ?? 0, sum)}%`}
          />
        ))}
      </div>
      {legend ? <CostMixLegend /> : null}
    </div>
  );
}
