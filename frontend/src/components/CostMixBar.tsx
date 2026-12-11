import { usdPerUnit } from "../lib/format";
import type { CostComponent, CostMix } from "../lib/types";
import { MINUTES_VIEW, type UnitView } from "../lib/units";

/** Validated categorical slots (UX spec §6.1) — data series never carry state. */
export const COST_COMPONENTS: { key: CostComponent; label: string; slot: 1 | 2 | 3 | 4 }[] = [
  { key: "stt", label: "STT", slot: 1 },
  { key: "llm", label: "LLM", slot: 2 },
  { key: "tts", label: "TTS", slot: 3 },
  { key: "telephony", label: "Telephony", slot: 4 },
];

/** One legend entry / bar segment. `key` is the component name (`OTHER_KEY` for the grouped rest). */
export type MixPart = { key: string; label: string; slot: 1 | 2 | 3 | 4 | 5 };

/** Internal key of the grouped bucket: not a legal component name, so a company's own "other" never collides. */
export const OTHER_KEY = "\u0000other";

const KNOWN = COST_COMPONENTS.map((c) => c.key as string);

/**
 * Aurva's voice legend applies when every name is a voice component and either the unit is minutes or all four are
 * there. A token company that sends only `llm` must see `llm`, not "STT · LLM · TTS · Telephony" with $0 rows.
 */
function voiceMix(keys: Set<string>, view: UnitView): boolean {
  if (![...keys].every((k) => KNOWN.includes(k))) return false;
  return view.unit === "minutes" || KNOWN.every((k) => keys.has(k));
}

/**
 * The components to draw for one mix or several (a table's rows share one legend). Aurva's four voice components
 * keep their labels and colours (see `voiceMix`); any other names (a self-serve company's own) show as typed,
 * coloured `--series-1..4` by position, and anything past the fourth is grouped as "Other".
 */
export function mixParts(mixes: CostMix | CostMix[], view: UnitView = MINUTES_VIEW): MixPart[] {
  const keys = new Set<string>();
  for (const mix of Array.isArray(mixes) ? mixes : [mixes]) for (const key of Object.keys(mix)) keys.add(key);
  if (voiceMix(keys, view)) return COST_COMPONENTS.map((c) => ({ key: c.key, label: c.label, slot: c.slot }));
  const ordered = [...KNOWN.filter((k) => keys.has(k)), ...[...keys].filter((k) => !KNOWN.includes(k)).sort()];
  const parts: MixPart[] = ordered.slice(0, 4).map((key, i) => ({ key, label: key, slot: (i + 1) as 1 | 2 | 3 | 4 }));
  if (ordered.length > 4) parts.push({ key: OTHER_KEY, label: "Other", slot: 5 });
  return parts;
}

/** A part's micros: the component's own, or for "Other" the sum of every component not drawn on its own. */
export function partValue(mix: CostMix, part: MixPart, parts: MixPart[]): number {
  if (part.key !== OTHER_KEY) return mix[part.key] ?? 0;
  const named = new Set(parts.map((p) => p.key));
  return Object.entries(mix).reduce((sum, [k, v]) => (named.has(k) ? sum : sum + v), 0);
}

const sumOf = (mix: CostMix) => Object.values(mix).reduce((sum, v) => sum + v, 0);
const share = (value: number, sum: number) => (sum > 0 ? Math.round((value / sum) * 100) : 0);
const price = (micros: number, view: UnitView) => `${usdPerUnit(micros, view.unit)}${view.suffix}`;

/** `Bluefin Health cost $0.125/min: STT $0.010/min (8%), LLM …` — the bar's text equivalent. */
export function costMixLabel(mix: CostMix, name?: string, view: UnitView = MINUTES_VIEW): string {
  const sum = sumOf(mix);
  const parts = mixParts(mix, view);
  const text = parts
    .map((p) => {
      const v = partValue(mix, p, parts);
      return `${p.label} ${price(v, view)} (${share(v, sum)}%)`;
    })
    .join(", ");
  return `${name ? `${name} cost` : "Cost"} ${price(sum, view)}: ${text}`;
}

/** Legend `STT · LLM · TTS · Telephony` (or `llm · embedding`), always shown with the chart (once per chart group). */
export function CostMixLegend({ mixes, view = MINUTES_VIEW }: { mixes?: CostMix[]; view?: UnitView }) {
  const parts = mixParts(mixes ?? [], view);
  return (
    <ul className="legend" aria-label="Cost components">
      {parts.map((c, i) => (
        <li key={c.key}>
          <span className={`sw s${c.slot}`} aria-hidden="true" />
          {c.label}
          {i < parts.length - 1 ? <span aria-hidden="true"> · </span> : null}
        </li>
      ))}
    </ul>
  );
}

type CostMixBarProps = {
  /** Micros per display unit (billable minute, 1K tokens, …), by component. */
  mix: CostMix;
  /** The company's unit (default minutes). */
  view?: UnitView;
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
export function CostMixBar({ mix, name, view = MINUTES_VIEW, scaleMicros, legend = true, size = "md" }: CostMixBarProps) {
  const sum = sumOf(mix);
  const scale = scaleMicros && scaleMicros > 0 ? scaleMicros : sum;
  const parts = mixParts(mix, view);
  const segments = parts.map((p) => ({ ...p, value: partValue(mix, p, parts) })).filter((p) => p.value > 0);
  return (
    <div className="costmix">
      <div
        className={`mix-bar${size === "sm" ? " sm" : ""}`}
        role="img"
        tabIndex={0}
        aria-label={costMixLabel(mix, name, view)}
        data-tip={parts.map((p) => `${p.label} ${usdPerUnit(partValue(mix, p, parts), view.unit)}`).join(" · ")}
      >
        {segments.map((c) => (
          <span
            key={c.key}
            className={`mseg s${c.slot}`}
            style={{ width: `${scale > 0 ? (c.value / scale) * 100 : 0}%` }}
            data-tip={`${c.label} · ${price(c.value, view)} · ${share(c.value, sum)}%`}
          />
        ))}
      </div>
      {legend ? <CostMixLegend mixes={[mix]} view={view} /> : null}
    </div>
  );
}
