"use client";

import { useState } from "react";

import { useToast } from "../../../components/Toast";
import { createPortalLink } from "../../../lib/api";

/** "Portal link ↗": asks for a fresh Stripe Customer Portal session on click (the URL is short-lived) and opens it in a new tab. */
export function PortalButton({ endCustomerId, label, small = false }: { endCustomerId: string; label?: string; small?: boolean }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  const open = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const { url } = await createPortalLink(endCustomerId);
      window.open(url, "_blank", "noopener");
    } catch {
      toast.show({ kind: "error", title: "Couldn't open the portal" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <button
      type="button"
      className={`btn btn-ghost${small ? " btn-sm" : ""}`}
      aria-label={label}
      aria-busy={busy || undefined}
      onClick={open}
    >
      Portal link ↗
    </button>
  );
}
