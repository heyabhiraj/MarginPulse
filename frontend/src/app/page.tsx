"use client";

import { ChangeEvent, FormEvent, useEffect, useMemo, useRef, useState } from "react";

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
  customers: Customer[];
  summary: {
    total_revenue: number;
    total_variable_cost: number;
    contribution_margin: number;
    contribution_margin_pct: number | null;
  };
  issues: string[];
};
type UsageItem = { operation_id: string; operation_type: string; quantity: number; unit_price: number; billing_status: string; created_at: string };
type BillingInfo = { usage_total: number; stripe_configured: boolean; subscription_events: { type: string; status: string; created_at: string }[] };
type DashboardUser = { email: string; customer_id: string };

const demoCustomers: Customer[] = [
  { customer_id: "cus_001", customer_name: "Northstar AI", revenue: 12000, total_variable_cost: 7150, infrastructure_cost: 1800, ai_api_cost: 4100, storage_cost: 350, processing_cost: 900, contribution_margin: 4850, contribution_margin_pct: 40.4, usage_units: 84000, classification: "profitable", cost_to_revenue_ratio: 0.596 },
  { customer_id: "cus_002", customer_name: "Orbit Analytics", revenue: 8400, total_variable_cost: 3320, infrastructure_cost: 1700, ai_api_cost: 900, storage_cost: 240, processing_cost: 480, contribution_margin: 5080, contribution_margin_pct: 60.5, usage_units: 46000, classification: "profitable", cost_to_revenue_ratio: 0.395 },
  { customer_id: "cus_003", customer_name: "Acme Workflow", revenue: 5600, total_variable_cost: 4700, infrastructure_cost: 1900, ai_api_cost: 2100, storage_cost: 180, processing_cost: 520, contribution_margin: 900, contribution_margin_pct: 16.1, usage_units: 72000, classification: "low-margin", cost_to_revenue_ratio: 0.839 },
  { customer_id: "cus_004", customer_name: "Beacon API", revenue: 3100, total_variable_cost: 980, infrastructure_cost: 450, ai_api_cost: 280, storage_cost: 90, processing_cost: 160, contribution_margin: 2120, contribution_margin_pct: 68.4, usage_units: 12000, classification: "profitable", cost_to_revenue_ratio: 0.316 },
  { customer_id: "cus_005", customer_name: "Cloud Harbor", revenue: 14500, total_variable_cost: 5600, infrastructure_cost: 2500, ai_api_cost: 1700, storage_cost: 520, processing_cost: 880, contribution_margin: 8900, contribution_margin_pct: 61.4, usage_units: 105000, classification: "profitable", cost_to_revenue_ratio: 0.386 },
];

const money = (value: number) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(value);

export default function Dashboard() {
  const [customers, setCustomers] = useState(demoCustomers);
  const [summary, setSummary] = useState<Analysis["summary"]>({ total_revenue: 43600, total_variable_cost: 21750, contribution_margin: 21850, contribution_margin_pct: 50.1 });
  const [apiKey, setApiKey] = useState("mp_demo_key_change_me");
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
      { type: "neutral", title: `${largestCategory[0]} is the largest cost category`, text: `${largestCategory[0]} costs total ${money(Number(largestCategory[1]))} in this dataset.` },
    ];
  }, [customers]);

  function rememberApiKey(event: ChangeEvent<HTMLInputElement>) {
    setApiKey(event.target.value);
  }

  async function refreshBilling() {
    const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
    const [usage, billing] = await Promise.all([
      fetch(`${apiUrl}/api/v1/usage`, { credentials: "include" }).then((response) => response.ok ? response.json() : null),
      fetch(`${apiUrl}/api/v1/billing`, { credentials: "include" }).then((response) => response.ok ? response.json() : null),
    ]);
    if (usage) setUsageItems(usage.items);
    if (billing) setBillingInfo(billing);
  }

  useEffect(() => {
    fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/auth/me`, { credentials: "include" })
      .then(async (response) => {
        if (response.ok) {
          setUser(await response.json());
          refreshBilling().catch(() => undefined);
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
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/auth/login`, {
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
    } catch (error) {
      setLoginMessage(error instanceof Error ? error.message : "Could not sign in");
    }
  }

  async function logout() {
    await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/auth/logout`, { method: "POST", credentials: "include" });
    setUser(null);
    setUsageItems([]);
    setBillingInfo(null);
  }

  async function startCheckout() {
    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/billing/checkout`, {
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
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/analyze/customers`, {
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
      setAnalysisId(analysis.analysis_id);
      let leakageNotice = "";
      try {
        const leakageResponse = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/analyze/leakage`, {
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
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/analyze/pricing-simulation`, {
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
        <div className="sidebar-bottom"><div className="support-card"><span className="support-dot">✦</span><strong>Need a hand?</strong><p>Explore the docs or talk to our team.</p><a href="#setup">Visit documentation <span>↗</span></a></div><div className="profile"><div className="avatar">{user.email.slice(0, 2).toUpperCase()}</div><div><strong>{user.email}</strong><small>Signed-in workspace</small></div><button className="logout-button" onClick={logout}>Sign out</button></div></div>
      </aside>
      <section className="content">
        <header className="topbar"><div className="breadcrumb">Workspace <span>/</span> <strong>{section}</strong></div><div className="top-actions"><span className="period">Last 30 days <span>⌄</span></span><button aria-label="Notifications" className="icon-button">♧<i /></button><div className="avatar small-avatar">JD</div></div></header>
        <div className="page">
          <div className="page-heading"><div><div className="eyebrow"><span className="live-dot" /> {analysisId ? "ANALYZED DATASET" : "ILLUSTRATIVE DEMO DATA"}</div><h1>{section === "Overview" ? "Good morning" : section}</h1><p>Here’s how your customer economics are shaping up.</p></div><a className="button button-light" href="/customers.csv" download>↓ <span>Download sample CSV</span></a></div>
          <form className="upload-panel" onSubmit={uploadCsv}>
            <div className="upload-icon">↑</div><div className="upload-copy"><strong>Analyze your customer data</strong><span>Drop a CSV or choose a file to refresh your insights.</span></div>
            <input id="csv-file" name="file" type="file" accept=".csv,text/csv" required />
            <button type="submit" className="button button-dark">Upload CSV <span>↗</span></button>
            <span className="upload-note">{uploadMessage || "CSV · Up to 5 MB"}</span>
          </form>

          <div className="section-title"><div><h2>Profitability snapshot</h2><p>Customer-level performance across your analyzed accounts</p></div><button className="text-button">View report <span>→</span></button></div>
          <div className="metrics">
            <article className="metric-card"><div className="metric-label">Total revenue <span className="metric-icon purple">$</span></div><strong>{money(summary.total_revenue)}</strong><small>Based on current analyzed dataset</small></article>
            <article className="metric-card"><div className="metric-label">Variable costs <span className="metric-icon orange">↘</span></div><strong>{money(summary.total_variable_cost)}</strong><small>Based on current analyzed dataset</small></article>
            <article className="metric-card"><div className="metric-label">Contribution margin <span className="metric-icon green">◉</span></div><strong>{money(summary.contribution_margin)}</strong><small>{summary.contribution_margin_pct === null ? "N/A" : `${summary.contribution_margin_pct}%`} blended margin</small></article>
            <article className="metric-card"><div className="metric-label">Analyzed customers <span className="metric-icon blue">♙</span></div><strong>{customers.length}</strong><small>In the current dataset</small></article>
          </div>

          <div className="dashboard-grid">
            <section className="panel customer-panel"><div className="panel-heading"><div><h2>Customer profitability</h2><p>See who’s contributing — and who needs attention.</p></div><button className="more-button" aria-label="More customer options">···</button></div><div className="table-wrap"><table><thead><tr><th>Customer</th><th>Revenue</th><th>Variable cost</th><th>Contribution</th><th>Margin</th></tr></thead><tbody>{customers.map((customer) => <tr key={customer.customer_id}><td><div className="customer-name"><span className={`customer-avatar c-${customer.customer_id.slice(-1)}`}>{customer.customer_name.slice(0, 1)}</span><span><strong>{customer.customer_name}</strong><small>{customer.customer_id}</small></span></div></td><td>{money(customer.revenue)}</td><td>{money(customer.total_variable_cost)}</td><td className={customer.contribution_margin < 0 ? "negative" : ""}>{money(customer.contribution_margin)}</td><td><span className={`badge ${customer.classification}`}>{customer.contribution_margin_pct === null ? "—" : `${customer.contribution_margin_pct}%`}</span></td></tr>)}</tbody></table></div><div className="panel-footer"><span>Showing <strong>{customers.length}</strong> customers</span><button>View all customers <span>→</span></button></div></section>
            <aside className="insights-column"><div className="panel-heading insight-heading"><div><h2>Margin insights</h2><p>Signals worth your attention</p></div><span className="insight-badge">{insights.length}</span></div>{insights.map((insight) => <article key={insight.title} className={`insight-card ${insight.type}`}><span className="insight-symbol">{insight.type === "urgent" ? "!" : insight.type === "attention" ? "↗" : "✦"}</span><div><strong>{insight.title}</strong><p>{insight.text}</p></div><button aria-label="Open insight">↗</button></article>)}<a className="all-insights" href="#insights">Explore all insights <span>→</span></a></aside>
          </div>

          <div className="lower-grid">
            <section className="panel pricing-panel"><div className="panel-heading"><div><div className="mini-eyebrow">WHAT-IF ANALYSIS</div><h2>Explore a pricing change</h2><p>Estimate the margin impact of a price adjustment.</p></div><span className="simulation-icon">⌁</span></div><div className="slider-row"><label htmlFor="price-slider">Price increase</label><div className="slider-value">{priceIncrease}%</div></div><input id="price-slider" className="price-slider" type="range" min="0" max="40" value={priceIncrease} onChange={(event) => setPriceIncrease(Number(event.target.value))} /><div className="slider-bounds"><span>0%</span><span>40%</span></div><button className="button button-dark simulate-button" onClick={runSimulation}>Run simulation <span>→</span></button>{simulation && <div className="simulation-result"><span>Projected revenue <strong>{money(simulation.projected_revenue)}</strong></span><span>Projected contribution <strong>{money(simulation.projected_contribution_margin)}</strong></span></div>}<div className="assumption">ⓘ Assumes current usage and variable costs remain constant.</div></section>
            <section className="panel integration-panel" id="setup"><div className="panel-heading"><div><div className="mini-eyebrow">DEVELOPER TOOLS</div><h2>Connect your workflow</h2><p>One API key for your REST and MCP integrations.</p></div><span className="integration-icon">⌘</span></div><label className="key-label" htmlFor="api-key">Demo API key</label><div className="key-input"><input id="api-key" type="password" value={apiKey} onChange={rememberApiKey} aria-label="Demo API key" /><button type="button" onClick={() => navigator.clipboard?.writeText(apiKey)}>Copy</button></div><div className="integration-links"><a href="http://localhost:8000/docs" target="_blank" rel="noreferrer">REST API docs <span>↗</span></a><a href="https://modelcontextprotocol.io/" target="_blank" rel="noreferrer">MCP connection guide <span>↗</span></a></div><code className="mcp-command">python mcp-server/server.py · set MCP_API_KEY</code><p className="key-warning">Demo key only — replace before deploying. Production keys must never be embedded in frontend code.</p></section>
          </div>
          <div className="lower-grid billing-grid">
            <section className="panel billing-panel"><div className="panel-heading"><div><div className="mini-eyebrow">METERED USAGE</div><h2>Recent operations</h2><p>Internal ledger · chargeable use recorded on success</p></div><span className="integration-icon">◷</span></div>{usageItems.length ? <div className="usage-list">{usageItems.slice(0, 4).map((item) => <div className="usage-row" key={item.operation_id}><span><strong>{item.operation_type.replaceAll("_", " ")}</strong><small>{new Date(item.created_at).toLocaleString()}</small></span><span>{item.quantity} × {money(item.unit_price)}<small>{item.billing_status}</small></span></div>)}</div> : <p className="empty-usage">Usage history will appear after your first successful analysis.</p>}</section>
            <section className="panel billing-panel"><div className="panel-heading"><div><div className="mini-eyebrow">BILLING STATUS</div><h2>Stripe subscription</h2><p>{billingInfo?.stripe_configured ? "Stripe integration configured" : "Demo mode · Stripe not connected"}</p></div><span className={`billing-status-dot ${billingInfo?.stripe_configured ? "connected" : ""}`} /></div><div className="billing-total"><span>Recorded usage total</span><strong>{money(billingInfo?.usage_total ?? 0)}</strong></div>{billingInfo?.subscription_events?.length ? billingInfo.subscription_events.slice(0, 3).map((event) => <div className="billing-event" key={`${event.type}-${event.created_at}`}><span>{event.type}</span><strong>{event.status}</strong></div>) : <p className="empty-usage">No subscription or payment events recorded yet.</p>}<button className="checkout-button" onClick={startCheckout} disabled={!billingInfo?.stripe_configured}>Start Stripe Checkout</button>{checkoutMessage && <p className="checkout-message">{checkoutMessage}</p>}</section>
          </div>
          <footer className="footer"><span>© 2025 MarginPulse, Inc.</span><span><a href="#docs">Documentation</a><a href="#status"><i className="live-dot" /> All systems operational</a></span></footer>
        </div>
      </section>
    </main>
  );
}
