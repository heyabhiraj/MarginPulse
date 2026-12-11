import { Icon, type IconName } from "./Icon";
import type { DealStatus, InvoiceStatus, MarginStatus } from "../lib/types";

export type Tone = "good" | "warn" | "crit" | "neutral";
export type Status = MarginStatus | InvoiceStatus | DealStatus;

type Meta = { label: string; tone: Tone; icon: IconName; spin?: boolean };

/**
 * Every status the UI shows (UX spec §6.2, exact labels) — always icon + label, tint background, `*-text` ink,
 * never colour alone. Deal statuses follow ruling R-16; `no_usage` follows R-13.
 */
export const STATUS_META: Record<Status, Meta> = {
  // margin (S1/S2)
  healthy: { label: "Healthy", tone: "good", icon: "checkCircle" },
  at_risk: { label: "At risk", tone: "warn", icon: "alert" },
  below_floor: { label: "Below floor", tone: "crit", icon: "ban" },
  no_usage: { label: "No usage yet", tone: "neutral", icon: "dashed" },
  // invoice verification (S4)
  verifying: { label: "Verifying", tone: "neutral", icon: "spinner", spin: true },
  waiting: { label: "Waiting for usage", tone: "neutral", icon: "clock" },
  verified: { label: "Verified", tone: "good", icon: "check" },
  sent: { label: "Sent", tone: "neutral", icon: "mail" },
  held: { label: "Held", tone: "crit", icon: "pause" },
  released: { label: "Released", tone: "warn", icon: "alert" },
  paid: { label: "Paid", tone: "good", icon: "checkCircle" },
  payment_failed: { label: "Payment failed", tone: "crit", icon: "xCircle" },
  not_checked: { label: "Not checked", tone: "neutral", icon: "dashed" },
  shadow_match: { label: "Shadow: matches", tone: "neutral", icon: "eye" },
  shadow_mismatch: { label: "Shadow: mismatch", tone: "warn", icon: "eye" },
  // deal requests (S3)
  allowed: { label: "Allowed", tone: "good", icon: "checkCircle" },
  blocked: { label: "Blocked", tone: "crit", icon: "ban" },
  would_block: { label: "Would be blocked (shadow mode)", tone: "warn", icon: "eye" },
  override_pending: { label: "Pending approval", tone: "neutral", icon: "clock" },
  overridden: { label: "Allowed with override", tone: "warn", icon: "shield" },
  applying: { label: "Applying…", tone: "neutral", icon: "spinner", spin: true },
  applied: { label: "Applied", tone: "good", icon: "checkCircle" },
  failed: { label: "Failed", tone: "crit", icon: "xCircle" },
};

const UNKNOWN = (status: string): Meta => ({ label: status, tone: "neutral", icon: "dashed" });

export function statusMeta(status: string): Meta {
  return (STATUS_META as Record<string, Meta>)[status] ?? UNKNOWN(status);
}

/** Plain label for announcements and tooltips. */
export const statusLabel = (status: string) => statusMeta(status).label;

type StatusPillProps = {
  status: Status;
  /** Override the label, e.g. `Paid ···4242` or `Scheduled Jan 10`. Keep the status word first. */
  label?: string;
  size?: "md" | "lg";
  className?: string;
};

export function StatusPill({ status, label, size = "md", className }: StatusPillProps) {
  const meta = statusMeta(status);
  const cls = ["pill", meta.tone, size === "lg" ? "lg" : "", className ?? ""].filter(Boolean).join(" ");
  return (
    <span className={cls} data-status={status}>
      <Icon name={meta.icon} spin={meta.spin} />
      <span>{label ?? meta.label}</span>
    </span>
  );
}
