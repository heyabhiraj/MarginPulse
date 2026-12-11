"use client";

import { useState } from "react";

import { Icon } from "../../../components/Icon";
import { useToast } from "../../../components/Toast";
import { ApiError, createPortalLink } from "../../../lib/api";

/** What went wrong, in words for the person on screen (the server's own message where it says something useful). */
function portalError(e: unknown): string {
  const status = e instanceof ApiError ? e.status : 0;
  if (status === 409) return (e instanceof ApiError && e.message) || "Connect Stripe first.";
  if (status === 404) return "This customer isn't linked to Stripe yet.";
  return "Stripe couldn't open the portal. Try again.";
}

/**
 * "Portal link ↗": two steps so popup blockers stay out of the way. Click asks for a fresh Stripe Customer Portal
 * session (the URL is short-lived); then an "Open portal ↗" link appears for the user's own click. The URL lives
 * only in this component's state.
 */
export function PortalButton({ endCustomerId, forName, small = false }: { endCustomerId: string; forName?: string; small?: boolean }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [url, setUrl] = useState<string | null>(null);
  const cls = `btn btn-ghost${small ? " btn-sm" : ""}`;
  const suffix = forName ? ` for ${forName}` : "";

  const request = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const res = await createPortalLink(endCustomerId);
      setUrl(res.url);
    } catch (e) {
      toast.show({ kind: "error", title: "Couldn't open the portal", body: portalError(e) });
    } finally {
      setBusy(false);
    }
  };

  if (url) {
    return (
      <a
        className={cls}
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        aria-label={forName ? `Open portal ↗${suffix}` : undefined}
        onClick={() => setUrl(null)}
      >
        Open portal ↗
      </a>
    );
  }
  return (
    <button
      type="button"
      className={cls}
      aria-label={forName ? `${busy ? "Opening…" : "Portal link ↗"}${suffix}` : undefined}
      aria-busy={busy || undefined}
      aria-disabled={busy || undefined}
      onClick={request}
    >
      {busy ? (
        <>
          <Icon name="spinner" spin /> Opening…
        </>
      ) : (
        "Portal link ↗"
      )}
    </button>
  );
}
