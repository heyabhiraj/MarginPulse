"use client";

import { useState } from "react";

import { Icon } from "../../../components/Icon";
import { explainMargin, type MarginExplanation } from "../../../lib/api";

/**
 * "Explain this margin": a short plain-language reading written by Gemini. It only explains the numbers shown on
 * this page; it changes nothing. The numbers it was given are listed under "What was sent".
 */
export function ExplainCard({ customerId }: { customerId: string }) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<MarginExplanation | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run() {
    setBusy(true);
    setError(null);
    try {
      setResult(await explainMargin(customerId));
    } catch (err) {
      setResult(null);
      setError(err instanceof Error && err.message ? err.message : "Couldn't get an explanation right now.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card explain-card" aria-labelledby="explain-title">
      <div className="card-head">
        <div>
          <h2 id="explain-title">Explain this margin</h2>
          <p className="small muted">A short plain-language reading, written by AI from the numbers on this page.</p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={run} disabled={busy}>
          <Icon name="robot" /> {busy ? "Thinking…" : result ? "Explain again" : "Explain"}
        </button>
      </div>
      <div className="card-body" aria-live="polite">
        {error ? (
          <p className="field-err" role="alert">
            {error}
          </p>
        ) : null}
        {result ? (
          <>
            <p className="explain-text">{result.text}</p>
            <details className="explain-sent">
              <summary>What was sent</summary>
              <p className="small muted">
                Only these totals went to {result.model}. No customer name, id or call data. The explanation changes nothing in Stripe.
              </p>
              <pre>{JSON.stringify(result.sent, null, 2)}</pre>
            </details>
          </>
        ) : null}
      </div>
    </section>
  );
}
