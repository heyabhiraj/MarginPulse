"use client";

import { useId } from "react";

import { CancelAtSource, CANCEL_NOTE } from "../../../../components/CancelAtSource";
import { getReconcile } from "../../../../lib/api";
import { int } from "../../../../lib/format";
import type { UnitView } from "../../../../lib/units";
import { usePoll } from "../../../../lib/usePoll";

/**
 * Usage reconciliation (self-serve, finance admins, `features.cancel_at_source`): ledger vs Stripe per customer,
 * with "Cancel at source" for surplus usage MarginPulse itself recorded. Mount it only when the flag is on.
 */
export function ReconcileCard({ view }: { view: UnitView }) {
  const id = useId();
  const recon = usePoll(getReconcile, 30_000);
  const rows = recon.data?.customers ?? [];
  return (
    <section className="card recon-card" aria-labelledby={`${id}-recon`}>
      <h2 id={`${id}-recon`}>Usage reconciliation</h2>
      <p>{`Compares what Stripe has counted with your usage ledger, in ${view.plural}. ${CANCEL_NOTE}`}</p>
      {recon.error && !recon.data ? <p role="alert">{recon.error.message}</p> : null}
      {rows.length ? (
        <ul className="recon-list">
          {rows.map((r) => (
            <li key={r.end_customer_id}>
              <span className="recon-name">
                <strong>{r.name}</strong>
                <span>{`Stripe ${int(r.stripe_units)} · ledger ${int(r.ledger_units)}${r.surplus_units ? ` · ${int(r.surplus_units)} extra` : ""}`}</span>
              </span>
              {r.cancellable.length > 0 || r.reason ? (
                <CancelAtSource offer={r} endCustomerId={r.end_customer_id} onDone={recon.refresh} />
              ) : null}
            </li>
          ))}
        </ul>
      ) : recon.data ? (
        <p>No customers to reconcile yet.</p>
      ) : null}
    </section>
  );
}
