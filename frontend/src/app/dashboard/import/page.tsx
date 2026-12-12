"use client";

import { SettingsTabs } from "../../../components/SettingsTabs";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

type Customer = {
  customer_id: string;
  customer_name: string;
  revenue: number;
  total_variable_cost: number;
  contribution_margin: number;
  contribution_margin_pct: number | null;
  usage_units: number;
  classification: string;
  infrastructure_cost: number;
  ai_api_cost: number;
  storage_cost: number;
  processing_cost: number;
  cost_to_revenue_ratio: number | null;
};

type Analysis = {
  analysis_id: string;
  currency: string;
  customers: Customer[];
  summary: {
    currency: string;
    total_revenue: number;
    total_variable_cost: number;
    contribution_margin: number;
    contribution_margin_pct: number | null;
  };
  issues: string[];
};
type APIKeyItem = { id: number; name: string; created_at: string; revoked_at: string | null; is_active: boolean };

const demoCustomers: Customer[] = [
  { customer_id: "cus_001", customer_name: "Northstar AI", revenue: 12000, total_variable_cost: 7150, infrastructure_cost: 1800, ai_api_cost: 4100, storage_cost: 350, processing_cost: 900, contribution_margin: 4850, contribution_margin_pct: 40.4, usage_units: 84000, classification: "profitable", cost_to_revenue_ratio: 0.596 },
  { customer_id: "cus_002", customer_name: "Orbit Analytics", revenue: 8400, total_variable_cost: 3320, infrastructure_cost: 1700, ai_api_cost: 900, storage_cost: 240, processing_cost: 480, contribution_margin: 5080, contribution_margin_pct: 60.5, usage_units: 46000, classification: "profitable", cost_to_revenue_ratio: 0.395 },
  { customer_id: "cus_003", customer_name: "Acme Workflow", revenue: 5600, total_variable_cost: 4700, infrastructure_cost: 1900, ai_api_cost: 2100, storage_cost: 180, processing_cost: 520, contribution_margin: 900, contribution_margin_pct: 16.1, usage_units: 72000, classification: "low-margin", cost_to_revenue_ratio: 0.839 },
  { customer_id: "cus_004", customer_name: "Beacon API", revenue: 3100, total_variable_cost: 980, infrastructure_cost: 450, ai_api_cost: 280, storage_cost: 90, processing_cost: 160, contribution_margin: 2120, contribution_margin_pct: 68.4, usage_units: 12000, classification: "profitable", cost_to_revenue_ratio: 0.316 },
  { customer_id: "cus_005", customer_name: "Cloud Harbor", revenue: 14500, total_variable_cost: 5600, infrastructure_cost: 2500, ai_api_cost: 1700, storage_cost: 520, processing_cost: 880, contribution_margin: 8900, contribution_margin_pct: 61.4, usage_units: 105000, classification: "profitable", cost_to_revenue_ratio: 0.386 },
];

const money = (value: number, currency = "USD") => new Intl.NumberFormat("en-US", { style: "currency", currency, maximumFractionDigits: 0 }).format(value);
const apiBaseUrl = "/api/v1";

/** S8 — Quick check (CSV): the original MarginPulse MVP flow inside the dashboard shell. No functional change. */
export default function QuickCheckPage() {
  const [customers, setCustomers] = useState(demoCustomers);
  const [summary, setSummary] = useState<Analysis["summary"]>({ total_revenue: 43600, total_variable_cost: 21750, contribution_margin: 21850, contribution_margin_pct: 50.1, currency: "USD" });
  const [currency, setCurrency] = useState("USD");
  const [apiKeys, setApiKeys] = useState<APIKeyItem[]>([]);
  const [newApiKeyName, setNewApiKeyName] = useState("");
  const [newlyCreatedKey, setNewlyCreatedKey] = useState("");
  const [apiKeyMessage, setApiKeyMessage] = useState("");
  const [uploadMessage, setUploadMessage] = useState("");
  const [priceIncrease, setPriceIncrease] = useState(10);
  const [simulation, setSimulation] = useState<{ projected_revenue: number; projected_contribution_margin: number } | null>(null);
  const [analysisId, setAnalysisId] = useState("");
  const operationKeys = useRef(new Map<string, { analysis: string; leakage: string }>());
  const pricingKeys = useRef(new Map<string, string>());

  const insights = useMemo(() => {
    const losses = customers.filter((customer) => customer.contribution_margin < 0);
    const thin = customers.filter((customer) => (customer.contribution_margin_pct ?? 0) < 20);
    const highCost = customers.filter((customer) => (customer.cost_to_revenue_ratio ?? 0) > 0.8);
    const categories = [
      ["AI API", customers.reduce((sum, item) => sum + item.ai_api_cost, 0)],
      ["Infrastructure", customers.reduce((sum, item) => sum + item.infrastructure_cost, 0)],
      ["Storage", customers.reduce((sum, item) => sum + item.storage_cost, 0)],
      ["Processing", customers.reduce((sum, item) => sum + item.processing_cost, 0)],
    ].sort((a, b) => Number(b[1]) - Number(a[1]));
    const largestCategory = categories[0];
    return [
      { type: losses.length ? "urgent" : "positive", title: losses.length ? `${losses.length} account(s) are margin-negative` : "No loss-making customers detected", text: losses.length ? losses.map((item) => item.customer_name).join(", ") : "All analyzed customers currently cover variable costs." },
      { type: highCost.length || thin.length ? "attention" : "positive", title: highCost.length ? `${highCost.length} customer(s) spend over 80% of revenue` : `${thin.length} customer(s) have margins below 20%`, text: highCost.length ? highCost.map((item) => item.customer_name).join(", ") : thin.length ? `${thin.map((item) => item.customer_name).join(", ")} may warrant a usage or pricing review.` : "No customer exceeds either deterministic watch threshold." },
      { type: "neutral", title: `${largestCategory[0]} is the largest cost category`, text: `${largestCategory[0]} costs total ${money(Number(largestCategory[1]), currency)} in this dataset.` },
    ];
  }, [customers, currency]);

  async function refreshApiKeys() {
    const response = await fetch(`${apiBaseUrl}/auth/api-keys`, { credentials: "include" });
    if (!response.ok) throw new Error("Could not load API keys");
    const result = await response.json();
    setApiKeys(result.items);
  }

  useEffect(() => {
    refreshApiKeys().catch(() => setApiKeyMessage("Could not load API keys."));
  }, []);

  async function createApiKey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setApiKeyMessage("");
    setNewlyCreatedKey("");
    try {
      const response = await fetch(`${apiBaseUrl}/auth/api-keys`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ name: newApiKeyName }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error?.message ?? "Could not create API key");
      setNewlyCreatedKey(result.api_key);
      setNewApiKeyName("");
      await refreshApiKeys();
    } catch (error) {
      setApiKeyMessage(error instanceof Error ? error.message : "Could not create API key");
    }
  }

  async function revokeApiKey(id: number) {
    setApiKeyMessage("");
    try {
      const response = await fetch(`${apiBaseUrl}/auth/api-keys/${id}`, { method: "DELETE", credentials: "include" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error?.message ?? "Could not revoke API key");
      await refreshApiKeys();
    } catch (error) {
      setApiKeyMessage(error instanceof Error ? error.message : "Could not revoke API key");
    }
  }

  async function revokeAllSessions() {
    const response = await fetch(`${apiBaseUrl}/auth/sessions/revoke`, { method: "POST", credentials: "include" });
    // Every session (this one included) is now invalid; reloading the dashboard shows sign-in.
    if (response.ok) window.location.assign("/dashboard/import");
  }

  async function uploadCsv(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = (new FormData(form).get("file") as File | null);
    if (!file) return;
    const fileKey = `${file.name}:${file.size}:${file.lastModified}`;
    if (!operationKeys.current.has(fileKey)) {
      operationKeys.current.set(fileKey, { analysis: crypto.randomUUID(), leakage: crypto.randomUUID() });
    }
    const keys = operationKeys.current.get(fileKey)!;
    setUploadMessage("Analyzing CSV…");
    const data = new FormData();
    data.append("file", file);
    try {
      const response = await fetch(`${apiBaseUrl}/analyze/customers`, {
        method: "POST",
        headers: { "Idempotency-Key": keys.analysis },
        credentials: "include",
        body: data,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error?.message ?? "Analysis failed");
      const analysis = result as Analysis;
      setCustomers(analysis.customers);
      setSummary(analysis.summary);
      setCurrency(analysis.currency);
      setAnalysisId(analysis.analysis_id);
      let leakageNotice = "";
      try {
        const leakageResponse = await fetch(`${apiBaseUrl}/analyze/leakage`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": keys.leakage },
          credentials: "include",
          body: JSON.stringify({ analysis_id: analysis.analysis_id }),
        });
        if (!leakageResponse.ok) leakageNotice = " · leakage report not available";
        else operationKeys.current.delete(fileKey);
      } catch {
        leakageNotice = " · leakage report not available";
      }
      setUploadMessage(`Analysis complete · ${analysis.customers.length} customers · ${analysis.issues.length} row issue(s)${leakageNotice}`);
      form.reset();
    } catch (error) {
      setUploadMessage(error instanceof Error ? error.message : "Could not reach the API. Start the backend and check your API key.");
    }
  }

  async function runSimulation() {
    const simulationKey = `${analysisId || JSON.stringify(customers)}:${priceIncrease}`;
    if (!pricingKeys.current.has(simulationKey)) pricingKeys.current.set(simulationKey, crypto.randomUUID());
    try {
      const response = await fetch(`${apiBaseUrl}/analyze/pricing-simulation`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": pricingKeys.current.get(simulationKey)! },
        credentials: "include",
        body: JSON.stringify({ ...(analysisId ? { analysis_id: analysisId } : { customers }), price_increase_pct: priceIncrease }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error?.message ?? "Simulation failed");
      setSimulation(result.result);
      pricingKeys.current.delete(simulationKey);
    } catch (error) {
      setUploadMessage(error instanceof Error ? error.message : "Pricing simulation failed");
    }
  }

  return (
    <div className="legacy-import">
      <SettingsTabs />
      <div className="page-head">
        <div>
          <h1>Quick margin check from a CSV</h1>
          <p>Upload one row per customer with revenue and variable costs. Useful before you connect Stripe.</p>
        </div>
        <div className="actions">
          <a className="btn btn-secondary" href="/customers.csv" download>
            <span aria-hidden="true">↓</span> Download sample CSV
          </a>
        </div>
      </div>
      <div className="eyebrow"><span className="live-dot" aria-hidden="true" /> {analysisId ? `ANALYZED DATASET · ${currency}` : `ILLUSTRATIVE DEMO DATA · ${currency}`}</div>
      <form className="upload-panel" onSubmit={uploadCsv}>
        <div className="upload-icon" aria-hidden="true">↑</div><div className="upload-copy"><strong>Analyze your customer data</strong><span>Drop a CSV or choose a file to refresh your insights.</span></div>
        <input id="csv-file" name="file" type="file" accept=".csv,text/csv" aria-label="CSV file" required />
        <button type="submit" className="button button-dark">Upload CSV <span aria-hidden="true">↗</span></button>
        <span className="upload-note" role="status">{uploadMessage || "CSV · Up to 5 MB"}</span>
      </form>

      <div className="section-title"><div><h2>Profitability snapshot</h2><p>Customer-level performance across your analyzed accounts</p></div></div>
      <div className="metrics">
        <article className="metric-card"><div className="metric-label">Total revenue <span className="metric-icon purple" aria-hidden="true">$</span></div><strong>{money(summary.total_revenue, currency)}</strong><small>Based on current analyzed dataset</small></article>
        <article className="metric-card"><div className="metric-label">Variable costs <span className="metric-icon orange" aria-hidden="true">↘</span></div><strong>{money(summary.total_variable_cost, currency)}</strong><small>Based on current analyzed dataset</small></article>
        <article className="metric-card"><div className="metric-label">Contribution margin <span className="metric-icon green" aria-hidden="true">◉</span></div><strong>{money(summary.contribution_margin, currency)}</strong><small>{summary.contribution_margin_pct === null ? "N/A" : `${summary.contribution_margin_pct}%`} blended margin</small></article>
        <article className="metric-card"><div className="metric-label">Analyzed customers <span className="metric-icon blue" aria-hidden="true">♙</span></div><strong>{customers.length}</strong><small>In the current dataset</small></article>
      </div>

      <div className="dashboard-grid">
        <section className="panel customer-panel"><div className="panel-heading"><div><h2>Customer profitability</h2><p>See who’s contributing — and who needs attention.</p></div></div><div className="table-wrap"><table><thead><tr><th scope="col">Customer</th><th scope="col">Revenue</th><th scope="col">Variable cost</th><th scope="col">Contribution</th><th scope="col">Margin</th></tr></thead><tbody>{customers.map((customer) => <tr key={customer.customer_id}><td><div className="customer-name"><span className={`customer-avatar c-${customer.customer_id.slice(-1)}`} aria-hidden="true">{customer.customer_name.slice(0, 1)}</span><span><strong>{customer.customer_name}</strong><small>{customer.customer_id}</small></span></div></td><td>{money(customer.revenue, currency)}</td><td>{money(customer.total_variable_cost, currency)}</td><td className={customer.contribution_margin < 0 ? "negative" : ""}>{money(customer.contribution_margin, currency)}</td><td><span className={`badge ${customer.classification}`}>{customer.contribution_margin_pct === null ? "—" : `${customer.contribution_margin_pct}%`}<span className="sr-only"> · {customer.classification.replace("-", " ")}</span></span></td></tr>)}</tbody></table></div><div className="panel-footer"><span>Showing <strong>{customers.length}</strong> customers</span></div></section>
        <aside className="insights-column" aria-labelledby="insights-title"><div className="panel-heading insight-heading"><div><h2 id="insights-title">Margin insights</h2><p>Signals worth your attention</p></div><span className="insight-badge">{insights.length}</span></div>{insights.map((insight) => <article key={insight.title} className={`insight-card ${insight.type}`}><span className="insight-symbol" aria-hidden="true">{insight.type === "urgent" ? "!" : insight.type === "attention" ? "↗" : "✦"}</span><div><strong>{insight.title}</strong><p>{insight.text}</p></div></article>)}</aside>
      </div>

      <div className="lower-grid">
        <section className="panel pricing-panel"><div className="panel-heading"><div><div className="mini-eyebrow">WHAT-IF ANALYSIS</div><h2>Explore a pricing change</h2><p>Estimate the margin impact of a price adjustment.</p></div><span className="simulation-icon" aria-hidden="true">⌁</span></div><div className="slider-row"><label htmlFor="price-slider">Price increase</label><div className="slider-value">{priceIncrease}%</div></div><input id="price-slider" className="price-slider" type="range" min="0" max="40" value={priceIncrease} aria-valuetext={`${priceIncrease} percent`} onChange={(event) => setPriceIncrease(Number(event.target.value))} /><div className="slider-bounds" aria-hidden="true"><span>0%</span><span>40%</span></div><button type="button" className="button button-dark simulate-button" onClick={runSimulation}>Run simulation <span aria-hidden="true">→</span></button>{simulation && <div className="simulation-result" role="status"><span>Projected revenue <strong>{money(simulation.projected_revenue, currency)}</strong></span><span>Projected contribution <strong>{money(simulation.projected_contribution_margin, currency)}</strong></span></div>}<div className="assumption">ⓘ Assumes current usage and variable costs remain constant.</div></section>
        <section className="panel integration-panel" id="setup">
          <div className="panel-heading"><div><div className="mini-eyebrow">DEVELOPER TOOLS</div><h2>API keys &amp; integrations</h2><p>Manage programmatic access and connect MCP clients.</p></div><span className="integration-icon" aria-hidden="true">⌘</span></div>
          <form className="api-key-create" onSubmit={createApiKey}><label htmlFor="api-key-name">Create an API key</label><div><input id="api-key-name" value={newApiKeyName} onChange={(event) => setNewApiKeyName(event.target.value)} placeholder="e.g. Production analytics" maxLength={100} required /><button className="button button-dark" type="submit">Create key</button></div></form>
          {newlyCreatedKey && <div className="new-api-key"><strong>Copy this key now; it will not be shown again.</strong><code>{newlyCreatedKey}</code><button type="button" onClick={() => navigator.clipboard?.writeText(newlyCreatedKey)}>Copy key</button></div>}
          {apiKeyMessage && <p className="api-key-message" role="status">{apiKeyMessage}</p>}
          <div className="api-key-list">{apiKeys.map((key) => <div className="api-key-row" key={key.id}><span><strong>{key.name}</strong><small>Created {new Date(key.created_at).toLocaleDateString()} · {key.is_active ? "Active" : "Revoked"}</small></span>{key.is_active && <button type="button" onClick={() => revokeApiKey(key.id)}>Revoke</button>}</div>)}</div>
          <div className="integration-links"><a href="/docs" target="_blank" rel="noreferrer">REST API docs <span aria-hidden="true">↗</span></a><a href="https://modelcontextprotocol.io/" target="_blank" rel="noreferrer">MCP docs <span aria-hidden="true">↗</span></a></div>
          <p className="mcp-command">Run <code>docker compose --profile mcp run --rm mcp</code> with <code>MCP_API_KEY</code> set to an active key. Tools use the same tenant-scoped analytics and usage ledger as REST.</p>
          <p className="key-warning">API key secrets are hashed at rest and shown only once. Revoke a key immediately if it is exposed.</p>
          <button type="button" className="checkout-button" onClick={revokeAllSessions}>Sign out all dashboard sessions</button>
        </section>
      </div>
    </div>
  );
}
