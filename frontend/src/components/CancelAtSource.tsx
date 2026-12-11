"use client";

import { useRef, useState } from "react";

import { Icon } from "./Icon";
import { useToast } from "./Toast";
import { cancelAtSource, toApiError } from "../lib/api";
import type { CancellableUsage } from "../lib/types";

/** Spike Q2: Stripe takes ~40–66 s to reflect a cancel; it only works before the period closes. */
export const CANCEL_NOTE = "Stripe can take about 90 seconds to reflect this, and only before the period closes.";
const NOT_AVAILABLE = "Nothing can be cancelled for this customer right now.";

type Offer = { cancellable?: CancellableUsage[]; cancel_allowed?: boolean; reason?: string | null };

/** Whether a row deserves the control at all: something to cancel, or a reason it can't be. */
export const hasCancelOffer = (o: Offer) => (o.cancellable?.length ?? 0) > 0 || Boolean(o.reason);

/**
 * "Cancel at source": withdraws the identifiers MarginPulse itself recorded from Stripe. Disabled (with the row's
 * `reason` as its tooltip) when the backend says no. The caller hides it when `features.cancel_at_source` is off.
 */
export function CancelAtSource({
  offer,
  endCustomerId,
  onDone,
}: {
  offer: Offer;
  /** The end customer's id, or a lookup for it (the demo's Stripe-sync rows are keyed by reference). */
  endCustomerId: string | (() => Promise<string | undefined>);
  onDone?(): void;
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  // Set synchronously: two clicks dispatched before React re-renders must not both POST.
  const inFlight = useRef(false);
  const identifiers = (offer.cancellable ?? []).map((c) => c.identifier);
  const allowed = Boolean(offer.cancel_allowed) && identifiers.length > 0;

  async function click() {
    if (!allowed || busy || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    try {
      const id = typeof endCustomerId === "string" ? endCustomerId : await endCustomerId();
      if (!id) throw new Error("Couldn't find this customer. Reload and try again.");
      const result = await cancelAtSource(id, identifiers);
      toast.show({ title: "Cancelled at Stripe", body: result.note ? `${result.note} ${CANCEL_NOTE}` : CANCEL_NOTE });
      onDone?.();
    } catch (err) {
      toast.show({ kind: "error", title: "Couldn't cancel at source", body: toApiError(err).message });
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  return (
    <button
      type="button"
      className={`btn btn-secondary btn-sm${busy ? " is-loading" : ""}`}
      aria-disabled={!allowed || busy || undefined}
      title={allowed ? undefined : (offer.reason ?? NOT_AVAILABLE)}
      onClick={click}
    >
      {busy ? <Icon name="spinner" spin /> : <Icon name="x" />}
      Cancel at source
    </button>
  );
}
