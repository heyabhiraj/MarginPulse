"use client";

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
type UsageItem = { operation_id: string; operation_type: string; quantity: number; unit_price: number; billing_status: string; created_at: string };
type BillingInfo = {
  usage_total: number;
  stripe_configured: boolean;
  subscription: { status: string; payment_status: string; current_period_end: string | null };
  subscription_events: { type: string; status: string; created_at: string }[];
  invoices: { event_type: string; status: string; invoice_number: string | null; currency: string; amount_paid: number; amount_due: number; hosted_invoice_url: string | null; invoice_pdf: string | null; created_at: string }[];
};
type DashboardUser = { email: string; customer_id: string };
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

export default function Dashboard() {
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
  const [section, setSection] = useState("Overview");
  const [analysisId, setAnalysisId] = useState("");
  const [usageItems, setUsageItems] = useState<UsageItem[]>([]);
  const [billingInfo, setBillingInfo] = useState<BillingInfo | null>(null);
  const [checkoutMessage, setCheckoutMessage] = useState("");
  const [user, setUser] = useState<DashboardUser | null>(null);
  const [authReady, setAuthReady] = useState(false);
  const [loginEmail, setLoginEmail] = useState("owner@example.com");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginMessage, setLoginMessage] = useState("");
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

  async function refreshBilling() {
    const [usage, billing] = await Promise.all([
      fetch(`${apiBaseUrl}/usage`, { credentials: "include" }).then((response) => response.ok ? response.json() : null),
      fetch(`${apiBaseUrl}/billing`, { credentials: "include" }).then((response) => response.ok ? response.json() : null),
    ]);
    if (usage) setUsageItems(usage.items);
    if (billing) setBillingInfo(billing);
  }

  async function refreshApiKeys() {
    const response = await fetch(`${apiBaseUrl}/auth/api-keys`, { credentials: "include" });
    if (!response.ok) throw new Error("Could not load API keys");
    const result = await response.json();
    setApiKeys(result.items);
  }

  useEffect(() => {
    fetch(`${apiBaseUrl}/auth/me`, { credentials: "include" })
      .then(async (response) => {
        if (response.ok) {
          setUser(await response.json());
          refreshBilling().catch(() => undefined);
          refreshApiKeys().catch(() => setApiKeyMessage("Could not load API keys."));
        } else {
          setUser(null);
        }
      })
      .catch(() => setUser(null))
      .finally(() => setAuthReady(true));
  }, []);

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoginMessage("");
    try {
      const response = await fetch(`${apiBaseUrl}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ email: loginEmail, password: loginPassword }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error?.message ?? "Sign in failed");
      setUser(result.user);
      setLoginPassword("");
      refreshBilling().catch(() => undefined);
      refreshApiKeys().catch(() => setApiKeyMessage("Could not load API keys."));
    } catch (error) {
      setLoginMessage(error instanceof Error ? error.message : "Could not sign in");
    }
  }

  async function logout() {
    await fetch(`${apiBaseUrl}/auth/logout`, { method: "POST", credentials: "include" });
    setUser(null);
    setUsageItems([]);
    setBillingInfo(null);
  }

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
    if (response.ok) {
      setUser(null);
      setApiKeys([]);
      setUsageItems([]);
      setBillingInfo(null);
    }
  }

  async function startCheckout() {
    try {
      const response = await fetch(`${apiBaseUrl}/billing/checkout`, {
        method: "POST",
        credentials: "include",
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error?.message ?? "Could not start Checkout");
      window.location.assign(result.checkout_url);
    } catch (error) {
      setCheckoutMessage(error instanceof Error ? error.message : "Could not start Stripe Checkout");
    }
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
      refreshBilling().catch(() => undefined);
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
      refreshBilling().catch(() => undefined);
    } catch (error) {
      setUploadMessage(error instanceof Error ? error.message : "Pricing simulation failed");
    }
  }

  if (!authReady) return <main className="login-screen"><div className="login-card"><span className="brand-mark">M</span><p>Checking your secure session…</p></div></main>;
  if (!user) return <main className="login-screen"><form className="login-card" onSubmit={login}><span className="brand-mark">M</span><div className="mini-eyebrow">MARGINPULSE WORKSPACE</div><h1>Welcome back</h1><p>Sign in to your profitability dashboard.</p><label htmlFor="login-email">Email</label><input id="login-email" type="email" autoComplete="username" value={loginEmail} onChange={(event) => setLoginEmail(event.target.value)} required /><label htmlFor="login-password">Password</label><input id="login-password" type="password" autoComplete="current-password" value={loginPassword} onChange={(event) => setLoginPassword(event.target.value)} required /><button className="button button-dark" type="submit">Sign in <span>→</span></button>{loginMessage && <span className="login-error">{loginMessage}</span>}<small>Local demo credentials are listed in the setup guide.</small></form></main>;

  const navigation = ["Overview", "Customers", "Insights", "Pricing", "Integrations", "Usage & billing"];
  return (
    <main className="shell">
      <aside className="sidebar">
        <a className="brand" href="#"><span className="brand-mark">M</span><span>marginpulse<small>PROFIT INTELLIGENCE</small></span></a>
        <div className="workspace"><span className="workspace-icon">N</span><span>Northstar Labs<small>Growth plan</small></span><span className="chevron">⌄</span></div>
        <div className="nav-label">WORKSPACE</div>
        <nav aria-label="Main navigation">
          {navigation.map((item, index) => <button key={item} className={`nav-link ${section === item ? "active" : ""}`} onClick={() => setSection(item)}><span className="nav-icon">{["◫", "▤", "◈", "⌁", "⌘", "◷"][index]}</span>{item}{item === "Insights" && <span className="nav-count">3</span>}</button>)}
        </nav>
        <div className="sidebar-bottom"><div className="support-card"><span className="support-dot">✦</span><strong>Need a hand?</strong><p>Explore API docs and MCP setup instructions.</p><a href="#setup">Integration settings <span>↗</span></a></div><div className="profile"><div className="avatar">{user.email.slice(0, 2).toUpperCase()}</div><div><strong>{user.email}</strong><small>Signed-in workspace</small></div><button className="logout-button" onClick={logout}>Sign out</button></div></div>
      </aside>
      <section className="content">
        <header className="topbar"><div className="breadcrumb">Workspace <span>/</span> <strong>{section}</strong></div><div className="top-actions"><span className="period">Last 30 days <span>⌄</span></span><button aria-label="Notifications" className="icon-button">♧<i /></button><div className="avatar small-avatar">JD</div></div></header>
        <div className="page">
          <div className="page-heading"><div><div className="eyebrow"><span className="live-dot" /> {analysisId ? `ANALYZED DATASET · ${currency}` : `ILLUSTRATIVE DEMO DATA · ${currency}`}</div><h1>{section === "Overview" ? "Good morning" : section}</h1><p>{section === "Overview" ? "Here’s how your customer economics are shaping up." : `Review your ${section.toLowerCase()} workspace.`}</p></div>{(section === "Overview" || section === "Customers") && <a className="button button-light" href="/customers.csv" download>↓ <span>Download sample CSV</span></a>}</div>
          <form className="upload-panel" hidden={section !== "Overview" && section !== "Customers"} onSubmit={uploadCsv}>
            <div className="upload-icon">↑</div><div className="upload-copy"><strong>Analyze your customer data</strong><span>Drop a CSV or choose a file to refresh your insights.</span></div>
            <input id="csv-file" name="file" type="file" accept=".csv,text/csv" required />
            <button type="submit" className="button button-dark">Upload CSV <span>↗</span></button>
            <span className="upload-note">{uploadMessage || "CSV · Up to 5 MB"}</span>
          </form>

          <div className="section-title" hidden={section !== "Overview"}><div><h2>Profitability snapshot</h2><p>Customer-level performance across your analyzed accounts</p></div></div>
          <div className="metrics" hidden={section !== "Overview"}>
            <article className="metric-card"><div className="metric-label">Total revenue <span className="metric-icon purple">$</span></div><strong>{money(summary.total_revenue, currency)}</strong><small>Based on current analyzed dataset</small></article>
            <article className="metric-card"><div className="metric-label">Variable costs <span className="metric-icon orange">↘</span></div><strong>{money(summary.total_variable_cost, currency)}</strong><small>Based on current analyzed dataset</small></article>
            <article className="metric-card"><div className="metric-label">Contribution margin <span className="metric-icon green">◉</span></div><strong>{money(summary.contribution_margin, currency)}</strong><small>{summary.contribution_margin_pct === null ? "N/A" : `${summary.contribution_margin_pct}%`} blended margin</small></article>
            <article className="metric-card"><div className="metric-label">Analyzed customers <span className="metric-icon blue">♙</span></div><strong>{customers.length}</strong><small>In the current dataset</small></article>
          </div>

          <div className="dashboard-grid">
            <section className="panel customer-panel" hidden={section !== "Overview" && section !== "Customers"}><div className="panel-heading"><div><h2>Customer profitability</h2><p>See who’s contributing — and who needs attention.</p></div></div><div className="table-wrap"><table><thead><tr><th>Customer</th><th>Revenue</th><th>Variable cost</th><th>Contribution</th><th>Margin</th></tr></thead><tbody>{customers.map((customer) => <tr key={customer.customer_id}><td><div className="customer-name"><span className={`customer-avatar c-${customer.customer_id.slice(-1)}`}>{customer.customer_name.slice(0, 1)}</span><span><strong>{customer.customer_name}</strong><small>{customer.customer_id}</small></span></div></td><td>{money(customer.revenue, currency)}</td><td>{money(customer.total_variable_cost, currency)}</td><td className={customer.contribution_margin < 0 ? "negative" : ""}>{money(customer.contribution_margin, currency)}</td><td><span className={`badge ${customer.classification}`}>{customer.contribution_margin_pct === null ? "—" : `${customer.contribution_margin_pct}%`}</span></td></tr>)}</tbody></table></div><div className="panel-footer"><span>Showing <strong>{customers.length}</strong> customers</span></div></section>
            <aside className="insights-column" hidden={section !== "Overview" && section !== "Insights"}><div className="panel-heading insight-heading"><div><h2>Margin insights</h2><p>Signals worth your attention</p></div><span className="insight-badge">{insights.length}</span></div>{insights.map((insight) => <article key={insight.title} className={`insight-card ${insight.type}`}><span className="insight-symbol">{insight.type === "urgent" ? "!" : insight.type === "attention" ? "↗" : "✦"}</span><div><strong>{insight.title}</strong><p>{insight.text}</p></div></article>)}</aside>
          </div>

          <div className="lower-grid">
            <section className="panel pricing-panel" hidden={section !== "Overview" && section !== "Pricing"}><div className="panel-heading"><div><div className="mini-eyebrow">WHAT-IF ANALYSIS</div><h2>Explore a pricing change</h2><p>Estimate the margin impact of a price adjustment.</p></div><span className="simulation-icon">⌁</span></div><div className="slider-row"><label htmlFor="price-slider">Price increase</label><div className="slider-value">{priceIncrease}%</div></div><input id="price-slider" className="price-slider" type="range" min="0" max="40" value={priceIncrease} onChange={(event) => setPriceIncrease(Number(event.target.value))} /><div className="slider-bounds"><span>0%</span><span>40%</span></div><button className="button button-dark simulate-button" onClick={runSimulation}>Run simulation <span>→</span></button>{simulation && <div className="simulation-result"><span>Projected revenue <strong>{money(simulation.projected_revenue, currency)}</strong></span><span>Projected contribution <strong>{money(simulation.projected_contribution_margin, currency)}</strong></span></div>}<div className="assumption">ⓘ Assumes current usage and variable costs remain constant.</div></section>
            <section className="panel integration-panel" id="setup" hidden={section !== "Overview" && section !== "Integrations"}>
              <div className="panel-heading"><div><div className="mini-eyebrow">DEVELOPER TOOLS</div><h2>API keys &amp; integrations</h2><p>Manage programmatic access and connect MCP clients.</p></div><span className="integration-icon">⌘</span></div>
              <form className="api-key-create" onSubmit={createApiKey}><label htmlFor="api-key-name">Create an API key</label><div><input id="api-key-name" value={newApiKeyName} onChange={(event) => setNewApiKeyName(event.target.value)} placeholder="e.g. Production analytics" maxLength={100} required /><button className="button button-dark" type="submit">Create key</button></div></form>
              {newlyCreatedKey && <div className="new-api-key"><strong>Copy this key now; it will not be shown again.</strong><code>{newlyCreatedKey}</code><button type="button" onClick={() => navigator.clipboard?.writeText(newlyCreatedKey)}>Copy key</button></div>}
              {apiKeyMessage && <p className="api-key-message" role="status">{apiKeyMessage}</p>}
              <div className="api-key-list">{apiKeys.map((key) => <div className="api-key-row" key={key.id}><span><strong>{key.name}</strong><small>Created {new Date(key.created_at).toLocaleDateString()} · {key.is_active ? "Active" : "Revoked"}</small></span>{key.is_active && <button type="button" onClick={() => revokeApiKey(key.id)}>Revoke</button>}</div>)}</div>
              <div className="integration-links"><a href="/docs" target="_blank" rel="noreferrer">REST API docs <span>↗</span></a><a href="https://modelcontextprotocol.io/" target="_blank" rel="noreferrer">MCP docs <span>↗</span></a></div>
              <p className="mcp-command">Run <code>docker compose --profile mcp run --rm mcp</code> with <code>MCP_API_KEY</code> set to an active key. Tools use the same tenant-scoped analytics and usage ledger as REST.</p>
              <p className="key-warning">API key secrets are hashed at rest and shown only once. Revoke a key immediately if it is exposed.</p>
              <button className="checkout-button" onClick={revokeAllSessions}>Sign out all dashboard sessions</button>
            </section>
          </div>
          <div className="lower-grid billing-grid">
            <section className="panel billing-panel" hidden={section !== "Overview" && section !== "Usage & billing"}><div className="panel-heading"><div><div className="mini-eyebrow">METERED USAGE</div><h2>Recent operations</h2><p>Internal ledger · chargeable use recorded on success</p></div><span className="integration-icon">◷</span></div>{usageItems.length ? <div className="usage-list">{usageItems.slice(0, 10).map((item) => <div className="usage-row" key={item.operation_id}><span><strong>{item.operation_type.replaceAll("_", " ")}</strong><small>{new Date(item.created_at).toLocaleString()}</small></span><span>{item.quantity} × {money(item.unit_price, "USD")}<small>{item.billing_status}</small></span></div>)}</div> : <p className="empty-usage">Usage history will appear after your first successful analysis.</p>}</section>
            <section className="panel billing-panel" hidden={section !== "Overview" && section !== "Usage & billing"}><div className="panel-heading"><div><div className="mini-eyebrow">BILLING STATUS</div><h2>Stripe subscription</h2><p>{billingInfo?.stripe_configured ? "Stripe integration configured" : "Demo mode · Stripe not connected"}</p></div><span className={`billing-status-dot ${billingInfo?.subscription.status === "active" ? "connected" : ""}`} /></div><div className="billing-total"><span>Subscription status</span><strong>{billingInfo?.subscription.status ?? "not_started"}</strong></div><div className="billing-total"><span>Payment status</span><strong>{billingInfo?.subscription.payment_status ?? "unknown"}</strong></div>{billingInfo?.subscription.current_period_end && <div className="billing-event">Current period ends {new Date(billingInfo.subscription.current_period_end).toLocaleDateString()}</div>}<div className="billing-total"><span>Recorded usage total (USD)</span><strong>{money(billingInfo?.usage_total ?? 0, "USD")}</strong></div>{billingInfo?.invoices.length ? billingInfo.invoices.map((invoice, index) => <div className="billing-event" key={`${invoice.invoice_number ?? index}-${invoice.created_at}`}><span>{invoice.invoice_number ?? invoice.event_type}<small>{new Date(invoice.created_at).toLocaleDateString()} · {invoice.status}</small></span><strong>{money(invoice.amount_paid || invoice.amount_due, invoice.currency)}</strong>{(invoice.hosted_invoice_url || invoice.invoice_pdf) && <a href={invoice.hosted_invoice_url ?? invoice.invoice_pdf ?? "#"} target="_blank" rel="noreferrer">View</a>}</div>) : <p className="empty-usage">Invoice history appears after Stripe sends invoice webhooks.</p>}<button className="checkout-button" onClick={startCheckout} disabled={!billingInfo?.stripe_configured}>Start Stripe Checkout</button>{checkoutMessage && <p className="checkout-message">{checkoutMessage}</p>}</section>
          </div>
          <footer className="footer"><span>© 2025 MarginPulse, Inc.</span><span><a href="#docs">Documentation</a><a href="#status"><i className="live-dot" /> All systems operational</a></span></footer>
        </div>
      </section>
    </main>
  );
}
