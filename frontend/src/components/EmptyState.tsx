import type { ReactNode } from "react";

import { Icon, type IconName } from "./Icon";

type EmptyStateProps = {
  icon?: IconName;
  title: string;
  /** One sentence. */
  children?: ReactNode;
  /** One next action (a link or button). */
  actions?: ReactNode;
  /** `error` renders the ErrorState variant (alert icon, critical tint). */
  tone?: "empty" | "error";
};

/** EmptyState / ErrorState (UX spec §6.2): icon, one sentence, one next action. */
export function EmptyState({ icon, title, children, actions, tone = "empty" }: EmptyStateProps) {
  const name = icon ?? (tone === "error" ? "alert" : "info");
  return (
    <div className={`empty${tone === "error" ? " error" : ""}`} role={tone === "error" ? "alert" : undefined}>
      <span className="empty-ic">
        <Icon name={name} />
      </span>
      <h2>{title}</h2>
      {children ? <p>{children}</p> : null}
      {actions ? <div className="actions">{actions}</div> : null}
    </div>
  );
}
