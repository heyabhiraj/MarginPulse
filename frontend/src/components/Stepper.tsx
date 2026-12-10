import type { ReactNode } from "react";

import { Icon, type IconName } from "./Icon";

export type StepState = "done" | "failed" | "pending" | "running" | "skipped";

const STEP: Record<StepState, { icon: IconName; word: string }> = {
  done: { icon: "check", word: "Done" },
  failed: { icon: "x", word: "Failed" },
  running: { icon: "spinner", word: "Running" },
  pending: { icon: "dashed", word: "Pending" },
  skipped: { icon: "minusCircle", word: "Skipped" },
};

export type Step = { state: StepState; title: ReactNode; detail?: ReactNode };

/** Vertical stepper (UX spec §6.2) for invoice verification and Setup. Each step states its status in words. */
export function Stepper({ steps, label }: { steps: Step[]; label: string }) {
  return (
    <ol className="stepper" aria-label={label}>
      {steps.map((step, index) => {
        const meta = STEP[step.state];
        return (
          <li key={index} className={`st-${step.state}`}>
            <span className="st-ic">
              <Icon name={meta.icon} spin={step.state === "running"} />
            </span>
            <div>
              <p className="st-title">
                {step.title}
                <span className="st-state">{meta.word}</span>
              </p>
              {step.detail ? <p className="st-detail">{step.detail}</p> : null}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
