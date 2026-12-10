import { useId, type ReactNode } from "react";

import { Icon, type IconName } from "./Icon";
import type { Tone } from "./StatusPill";

/** `idle` = no valid request yet (empty or invalid input). */
export type Verdict = "allowed" | "blocked" | "overridden" | "would_block" | "idle";

const VERDICTS: Record<Verdict, { label: string; tone: Tone; icon: IconName }> = {
  allowed: { label: "Allowed", tone: "good", icon: "checkCircle" },
  blocked: { label: "Blocked by margin floor", tone: "crit", icon: "ban" },
  overridden: { label: "Allowed with override", tone: "warn", icon: "shield" },
  would_block: { label: "Would be blocked (shadow mode)", tone: "warn", icon: "eye" },
  idle: { label: "Waiting for a valid request", tone: "neutral", icon: "info" },
};

type VerdictCardProps = {
  verdict: Verdict;
  /** e.g. "Bluefin Health · 10% off · next invoice only". */
  subtitle?: ReactNode;
  /** The plain-language sentence (UX spec §7 templates). */
  explanation?: ReactNode;
  /** MathCard, notes, dates. */
  children?: ReactNode;
  actions?: ReactNode;
  /** A new verdict is being fetched — dims the body and sets `aria-busy`. */
  busy?: boolean;
};

/**
 * Deal Desk verdict (UX spec §6.2): Allowed / Blocked by margin floor / Allowed with override / Would be blocked
 * (shadow mode). The label is a heading so it is reachable by heading navigation; colour is never the only cue.
 */
export function VerdictCard({ verdict, subtitle, explanation, children, actions, busy = false }: VerdictCardProps) {
  const titleId = useId();
  const meta = VERDICTS[verdict];
  const tone = meta.tone === "neutral" ? "" : ` ${meta.tone}`;
  return (
    <section className={`card verdict${tone}`} aria-labelledby={titleId} aria-busy={busy || undefined}>
      <div className="verdict-head" key={verdict}>
        <span className="verdict-ic">
          <Icon name={meta.icon} />
        </span>
        <div>
          <h2 className="verdict-label" id={titleId}>
            {meta.label}
          </h2>
          {subtitle ? <p className="verdict-sub">{subtitle}</p> : null}
        </div>
      </div>
      <div className="verdict-body">
        {verdict === "would_block" ? (
          <div className="strip warn verdict-note">
            <Icon name="eye" />
            <p>Shadow mode: applied anyway, recorded for review.</p>
          </div>
        ) : null}
        {explanation ? <p className="verdict-text">{explanation}</p> : null}
        {children}
        {actions ? <div className="verdict-actions">{actions}</div> : null}
      </div>
    </section>
  );
}
