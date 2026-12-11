"use client";

import { useId, useState } from "react";

import { Dialog } from "../../../components/Drawer";
import { Icon } from "../../../components/Icon";
import { useToast } from "../../../components/Toast";
import { setUsageAlert, toApiError } from "../../../lib/api";
import { int } from "../../../lib/format";
import type { UsageAlert } from "../../../lib/types";
import type { UnitView } from "../../../lib/units";
import { isFinanceAdmin, useCurrentUser } from "../../../lib/useCurrentUser";

/** Usage alerts are an extra: the UI shows them only while the company's `features.usage_alerts` is not off. */
export const alertsEnabled = (user: ReturnType<typeof useCurrentUser>) => user != null && user.tenant?.features?.usage_alerts !== false;

// --- banner dismissal (client-side, per alert) ----------------------------------------------------------------

export const DISMISSED_KEY = "mp.alerts.dismissed";
export const alertKey = (a: Pick<UsageAlert, "end_customer_id" | "triggered_at">) => `${a.end_customer_id}:${a.triggered_at}`;

function loadDismissed(): string[] {
  try {
    const raw = window.sessionStorage.getItem(DISMISSED_KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.filter((k): k is string => typeof k === "string") : [];
  } catch {
    return [];
  }
}

function saveDismissed(keys: string[]) {
  try {
    window.sessionStorage.setItem(DISMISSED_KEY, JSON.stringify(keys));
  } catch {
    // Storage blocked: the banner is hidden for this visit only.
  }
}

/** One dismissible banner per alert of this period. Stripe reports an alert about a minute late, so it says "recently". */
export function UsageAlertBanners({ alerts }: { alerts: UsageAlert[] | undefined }) {
  const user = useCurrentUser();
  const [dismissed, setDismissed] = useState<string[]>(loadDismissed);
  if (!alerts?.length || !alertsEnabled(user)) return null;
  const shown = alerts.filter((a) => !dismissed.includes(alertKey(a)));
  if (!shown.length) return null;
  const dismiss = (a: UsageAlert) => {
    const next = [...new Set([...dismissed, alertKey(a)])];
    setDismissed(next);
    saveDismissed(next);
  };
  return (
    <>
      {shown.map((a) => (
        <div key={alertKey(a)} className="strip info" role="group" aria-label="Usage alert">
          <Icon name="info" />
          <p>
            <strong>{a.message}</strong>
            <span className="muted"> Stripe reports usage alerts about a minute after the threshold is crossed.</span>
          </p>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => dismiss(a)} aria-label={`Dismiss alert for ${a.name}`}>
            Dismiss
          </button>
        </div>
      ))}
    </>
  );
}

// --- Set usage alert --------------------------------------------------------------------------------------------

/** Whole positive quantity from what was typed ("5,000,000" and "5 000 000" read as 5000000); null when it isn't one. */
export function parseThreshold(text: string): number | null {
  const digits = text.trim().replace(/[,\s_]/g, "");
  if (!/^\d+$/.test(digits)) return null;
  const n = Number(digits);
  return Number.isSafeInteger(n) && n > 0 ? n : null;
}

/** "Set usage alert" (finance admins, `features.usage_alerts`): a one-time Stripe alert at a quantity of the company's unit. */
export function UsageAlertButton({ endCustomerId, name, view }: { endCustomerId: string; name: string; view: UnitView }) {
  const user = useCurrentUser();
  const [open, setOpen] = useState(false);
  if (!isFinanceAdmin(user) || !alertsEnabled(user)) return null;
  return (
    <>
      <button type="button" className="btn btn-ghost" onClick={() => setOpen(true)}>
        Set usage alert
      </button>
      <UsageAlertDialog open={open} onClose={() => setOpen(false)} endCustomerId={endCustomerId} name={name} view={view} />
    </>
  );
}

function UsageAlertDialog({
  open,
  onClose,
  endCustomerId,
  name,
  view,
}: {
  open: boolean;
  onClose: () => void;
  endCustomerId: string;
  name: string;
  view: UnitView;
}) {
  const toast = useToast();
  const ids = useId();
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<"save" | "remove" | null>(null);

  // Cancel, Esc or a backdrop click all end up here: the next opening starts clean.
  const close = () => {
    setText("");
    setError("");
    onClose();
  };

  async function run(kind: "save" | "remove") {
    if (busy) return;
    let threshold: number | null = null;
    if (kind === "save") {
      threshold = parseThreshold(text);
      if (threshold == null) {
        setError(`Enter a whole number of ${view.plural} above zero.`);
        return;
      }
    }
    setBusy(kind);
    setError("");
    try {
      await setUsageAlert(endCustomerId, threshold);
      toast.show({
        title: threshold == null ? "Usage alert removed" : "Usage alert set",
        body: threshold == null ? `${name} no longer has an alert.` : `Stripe will alert when ${name} passes ${int(threshold)} ${view.plural}.`,
      });
      close();
    } catch (e) {
      setError(toApiError(e).message || "Couldn't update the alert. Try again.");
    } finally {
      setBusy(null);
    }
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title="Set usage alert"
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={() => run("remove")} aria-disabled={busy != null || undefined}>
            Remove alert
          </button>
          <button type="button" className="btn btn-primary" onClick={() => run("save")} aria-disabled={busy != null || undefined}>
            Save alert
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor={`${ids}-n`}>Alert me when {name} passes</label>
        <div className="alert-input">
          <input
            id={`${ids}-n`}
            className="input num"
            inputMode="numeric"
            autoComplete="off"
            value={text}
            aria-invalid={error ? true : undefined}
            aria-describedby={`${ids}-help${error ? ` ${ids}-err` : ""}`}
            onChange={(e) => {
              setText(e.target.value);
              setError("");
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") run("save");
            }}
          />
          <span>{view.plural}</span>
        </div>
        <p className="help" id={`${ids}-help`}>Stripe checks usage about once a minute.</p>
        <p className="field-err" id={`${ids}-err`} role="alert">
          {error ? (
            <>
              <Icon name="alert" />
              {error}
            </>
          ) : null}
        </p>
      </div>
    </Dialog>
  );
}
