"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";

import {
  connectProvider,
  deleteRate,
  disconnectProvider,
  getProviderDrift,
  getProviders,
  getRates,
  putRate,
  type ProviderDrift,
  type Rate,
} from "../../../lib/api";
import { isFinanceAdmin, useCurrentUser } from "../../../lib/useCurrentUser";

const PROVIDER_NAMES: Record<string, string> = { openai: "OpenAI", anthropic: "Anthropic" };
const usd = (micros: number | null) => (micros == null ? "n/a" : `$${(micros / 1_000_000).toFixed(2)}`);
const message = (err: unknown) => (err instanceof Error && err.message ? err.message : "Something went wrong.");

function RateCard({ finance }: { finance: boolean }) {
  const [rates, setRates] = useState<Rate[] | null>(null);
  const [form, setForm] = useState({ provider: "openai", model: "", input: "", output: "", cached: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    getRates().then((r) => setRates(r.rates)).catch((e) => setError(message(e)));
  }, []);
  useEffect(load, [load]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await putRate({
        provider: form.provider.trim().toLowerCase(),
        model: form.model.trim(),
        input_per_million_usd: form.input.trim(),
        output_per_million_usd: form.output.trim(),
        ...(form.cached.trim() ? { cached_input_per_million_usd: form.cached.trim() } : {}),
      });
      setForm({ ...form, model: "", input: "", output: "", cached: "" });
      load();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function remove(rate: Rate) {
    setError(null);
    try {
      await deleteRate(rate.provider, rate.model);
      load();
    } catch (err) {
      setError(message(err));
    }
  }

  return (
    <section className="card" aria-labelledby="rates-title">
      <div className="card-head">
        <div>
          <h2 id="rates-title">Rate card</h2>
          <p className="small muted">
            What each model costs you, in dollars per million tokens. Send token counts as <code>llm_usage</code> and MarginPulse prices
            the call from this table.
          </p>
        </div>
      </div>
      <div className="card-body">
        {rates && rates.length > 0 ? (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Provider</th>
                  <th>Model</th>
                  <th>Input</th>
                  <th>Output</th>
                  <th>Cached input</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {rates.map((r) => (
                  <tr key={`${r.provider}/${r.model}`}>
                    <td>{PROVIDER_NAMES[r.provider] ?? r.provider}</td>
                    <td>
                      <code>{r.model}</code>
                    </td>
                    <td className="num">${r.input_per_million_usd}</td>
                    <td className="num">${r.output_per_million_usd}</td>
                    <td className="num">{r.cached_input_per_million_usd ? `$${r.cached_input_per_million_usd}` : "same as input"}</td>
                    <td>
                      {finance ? (
                        <button type="button" className="btn btn-secondary" onClick={() => remove(r)}>
                          Remove
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : rates ? (
          <p className="muted">No rates yet. Add the models you use below.</p>
        ) : null}
        {finance ? (
          <form className="rate-form" onSubmit={save}>
            <label>
              Provider
              <input value={form.provider} onChange={(e) => setForm({ ...form, provider: e.target.value })} placeholder="openai" />
            </label>
            <label>
              Model
              <input value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} placeholder="the model name you call" />
            </label>
            <label>
              Input $ / 1M
              <input inputMode="decimal" value={form.input} onChange={(e) => setForm({ ...form, input: e.target.value })} placeholder="2.50" />
            </label>
            <label>
              Output $ / 1M
              <input inputMode="decimal" value={form.output} onChange={(e) => setForm({ ...form, output: e.target.value })} placeholder="10" />
            </label>
            <label>
              Cached input $ / 1M (optional)
              <input inputMode="decimal" value={form.cached} onChange={(e) => setForm({ ...form, cached: e.target.value })} />
            </label>
            <button type="submit" className="btn btn-primary" disabled={busy || !form.model.trim()}>
              Save rate
            </button>
          </form>
        ) : (
          <p className="small muted">Only finance admins can change rates.</p>
        )}
        {error ? (
          <p className="field-err" role="alert">
            {error}
          </p>
        ) : null}
        <p className="small muted">Use your own contracted prices. MarginPulse doesn&apos;t ship provider price lists, because they change.</p>
      </div>
    </section>
  );
}

function ProviderChecks({ finance }: { finance: boolean }) {
  const [connected, setConnected] = useState<Record<string, boolean>>({});
  const [drift, setDrift] = useState<ProviderDrift[]>([]);
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    getProviders()
      .then((r) => {
        setConnected(Object.fromEntries(r.providers.map((p) => [p.provider, p.connected])));
        if (r.providers.some((p) => p.connected)) return getProviderDrift().then((d) => setDrift(d.providers));
        setDrift([]);
      })
      .catch((e) => setError(message(e)));
  }, []);
  useEffect(load, [load]);

  async function connect(provider: string) {
    setBusy(provider);
    setError(null);
    try {
      await connectProvider(provider, keys[provider] ?? "");
      setKeys({ ...keys, [provider]: "" });
      load();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(null);
    }
  }
  async function disconnect(provider: string) {
    setError(null);
    try {
      await disconnectProvider(provider);
      load();
    } catch (err) {
      setError(message(err));
    }
  }

  return (
    <section className="card" aria-labelledby="providers-title">
      <div className="card-head">
        <div>
          <h2 id="providers-title">Check against your provider</h2>
          <p className="small muted">
            Connect a read-only admin key and MarginPulse compares what your calls reported with what the provider says it billed over the last 30
            days. These are whole-organization totals, so they check totals, not single calls.
          </p>
        </div>
      </div>
      <div className="card-body">
        {Object.keys(PROVIDER_NAMES).map((provider) => {
          const row = drift.find((d) => d.provider === provider);
          return (
            <div className="provider-row" key={provider}>
              <strong>{PROVIDER_NAMES[provider]}</strong>
              {connected[provider] ? (
                <>
                  <span className="chip">Connected</span>
                  {row?.error ? (
                    <span className="field-err">{row.error}</span>
                  ) : row ? (
                    <span>
                      Reported {usd(row.reported_micros)} ({row.reported_calls} calls) · provider billed {usd(row.provider_micros)} · gap{" "}
                      <strong>{row.drift_pct == null ? "n/a" : `${row.drift_pct}%`}</strong>
                    </span>
                  ) : null}
                  {finance ? (
                    <button type="button" className="btn btn-secondary" onClick={() => disconnect(provider)}>
                      Disconnect
                    </button>
                  ) : null}
                </>
              ) : finance ? (
                <>
                  <input
                    type="password"
                    autoComplete="off"
                    aria-label={`${PROVIDER_NAMES[provider]} admin key`}
                    placeholder="Admin key"
                    value={keys[provider] ?? ""}
                    onChange={(e) => setKeys({ ...keys, [provider]: e.target.value })}
                  />
                  <button type="button" className="btn btn-primary" disabled={busy === provider || !(keys[provider] ?? "").trim()} onClick={() => connect(provider)}>
                    Connect
                  </button>
                </>
              ) : (
                <span className="muted">Not connected</span>
              )}
            </div>
          );
        })}
        {error ? (
          <p className="field-err" role="alert">
            {error}
          </p>
        ) : null}
        <p className="small muted">
          The key is stored encrypted and used only to read cost reports. Gap = provider billed minus reported; calls count only when sent with{" "}
          <code>llm_usage</code>. Gemini has no cost-report API to connect.
        </p>
      </div>
    </section>
  );
}

export function CostsScreen() {
  const user = useCurrentUser();
  const finance = isFinanceAdmin(user);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Costs</h1>
          <p className="meta">Where each call&apos;s cost comes from, and a check against your model provider.</p>
        </div>
      </div>
      <RateCard finance={finance} />
      <ProviderChecks finance={finance} />
    </>
  );
}
