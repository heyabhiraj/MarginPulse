import { COST_DRIVERS, COST_VARIANCE_NOTE, PRICING_MODELS } from "../lib/pricingModels";

const faqs = [
  {
    question: "What does MarginPulse check?",
    answer: "Two rules. No minute is sold below cost plus your margin floor: every discount or plan change is checked against the customer's real cost per minute first. And no usage invoice is charged until Stripe's numbers match your call ledger to the minute and the cent.",
  },
  {
    question: "Do I have to change how I bill in Stripe?",
    answer: "No. MarginPulse works with your Stripe meters, tiered prices and subscriptions. Import the subscriptions you already have from the Setup screen, or onboard new contact centers with a Stripe Checkout link.",
  },
  {
    question: "What happens in shadow mode?",
    answer: "MarginPulse records what it would block or hold, but doesn't stop anything. Switch to enforce in Setup once you trust the numbers.",
  },
  {
    question: "Can I still run a quick check from a CSV?",
    answer: "Yes. The original CSV margin check is under Quick check (CSV) in the dashboard. It estimates margins from the file you upload and does not touch Stripe.",
  },
  {
    question: "Is it only for voice AI?",
    answer: "No. Voice AI is the demo, but any product billed per unit through Stripe fits: minutes, tokens, requests or a custom unit. You define the unit and your own cost components (for example model, storage or carrier fees) when you set up a plan.",
  },
  {
    question: "Is the demo data real?",
    answer: "No. Aurva Voice and its contact centers are fictional, the figures on this page are illustrative, and the demo runs in a Stripe sandbox.",
  },
];

const capabilities = [
  {
    number: "01",
    title: "Watch margin per customer",
    description: "Your cost per unit (for voice: speech-to-text, LLM, text-to-speech and telephony) against the price each customer pays, worst margin first.",
    icon: "↗",
  },
  {
    number: "02",
    title: "Stop deals that sell below cost",
    description: "Discounts and plan changes are checked against the customer's last 30 days of cost before they reach Stripe. A blocked request needs a second finance admin.",
    icon: "⌁",
  },
  {
    number: "03",
    title: "Charge only verified invoices",
    description: "Every renewal draft is compared with your call ledger. A match is charged; a mismatch is held with the difference until someone fixes it.",
    icon: "＋",
  },
];

const CALL_EXAMPLE = `curl -X POST $BASE/api/v1/calls \\
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \\
  -d '{"calls":[{
    "call_id": "call_123",
    "customer": "cc_bluefin",
    "started_at": "2026-01-01T10:00:00Z",
    "duration_seconds": 187,
    "costs": {"stt": "0.031", "llm": "0.171",
              "tts": "0.140", "telephony": "0.047"}
  }]}'`;

const USAGE_EXAMPLE = `curl -X POST $BASE/api/v1/usage \\
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \\
  -d '{"events":[{
    "event_id": "ev_1",
    "customer": "acme_c1",
    "occurred_at": "2026-01-01T10:00:00Z",
    "quantity": 40000,
    "costs": {"llm": "0.0300", "embedding": "0.0012"}
  }]}'`;

export default function Home() {
  return (
    <main className="home">
      <header className="home-nav">
        <a className="home-brand" href="#top" aria-label="MarginPulse home">
          <span className="home-brand-mark" aria-hidden="true">M</span>
          <span>MarginPulse</span>
        </a>
        <nav className="home-nav-links" aria-label="Main navigation">
          <a href="#platform">Platform</a>
          <a href="#cost-gap">The cost gap</a>
          <a href="#stripe">With Stripe</a>
          <a href="#connect">API &amp; MCP</a>
          <a href="#how-it-works">How it works</a>
          <a href="#faq">FAQs</a>
          <a href="/dashboard">Sign in</a>
          <a href="/register">Register</a>
        </nav>
        <a className="home-nav-cta" href="/dashboard">Open dashboard <span aria-hidden="true">↗</span></a>
      </header>

      <section className="home-hero" id="top">
        <div className="hero-copy">
          <h1>You bill per minute, token or request. <em>Your costs aren&apos;t flat.</em></h1>
          <p className="hero-description">
            MarginPulse sits on your Stripe usage billing and makes sure no unit is sold below cost and no usage invoice goes out wrong.
          </p>
          <div className="hero-actions">
            <a className="home-button home-button-dark" href="/dashboard">Try the live demo <span aria-hidden="true">→</span></a>
            <a className="hero-secondary" href="#platform">See how it works <span aria-hidden="true">↓</span></a>
          </div>
          <p className="hero-note"><span aria-hidden="true">✳</span> Built for usage-based products billed through Stripe: voice AI, LLM APIs, messaging and compute.</p>
          <div className="hero-demo" aria-label="Live demo sign-in">
            <strong>Live demo · Stripe sandbox, fictional data</strong>
            <span>Admin: <code>finance@aurva.example</code></span>
            <span>Deal desk: <code>sales@aurva.example</code></span>
            <span>Password: <code>demo@1234567</code></span>
          </div>
        </div>

        <div className="hero-visual" aria-label="Illustrative Margin Pulse preview">
          <div className="visual-orbit orbit-one" />
          <div className="visual-orbit orbit-two" />
          <div className="preview-card">
            <div className="preview-top">
              <div><span className="preview-kicker">MARGIN PULSE</span><strong>Margin by contact center</strong></div>
              <span className="preview-menu">···</span>
            </div>
            <div className="preview-metrics">
              <div><span>Blended margin</span><strong className="preview-green">37%</strong><small>Floor 25%</small></div>
              <div><span>Below floor</span><strong>1 of 3</strong><small>Illustrative sample</small></div>
            </div>
            <div className="preview-chart">
              <div className="chart-label"><span>Margin vs floor</span><span>Sample data</span></div>
              <div className="chart-bars" aria-hidden="true">
                <i className="bar-highlight" style={{ height: "18%" }} /><i style={{ height: "82%" }} /><i style={{ height: "64%" }} />
              </div>
              <div className="chart-axis"><span>Bluefin</span><span>Lantern</span><span>Northwind</span></div>
            </div>
            <div className="preview-insight"><span className="insight-mark">↗</span><span><strong>Bluefin Health is below your floor</strong><small>Illustrative · review it on Margin Pulse</small></span><span className="insight-arrow">→</span></div>
          </div>
          <div className="visual-caption"><span className="caption-dot" /> Every unit priced above cost</div>
        </div>
      </section>

      <section className="home-proof" aria-label="Product principles">
        <span>BUILT ON STRIPE USAGE BILLING</span>
        <div><i>◈</i> Margin floor on every deal</div>
        <div><i>⌁</i> Invoices verified before they charge</div>
        <div><i>◎</i> Tamper-evident audit trail</div>
      </section>

      <section className="home-platform" id="platform">
        <div className="section-intro">
          <span className="home-eyebrow">TWO CHECKS, ALWAYS ON</span>
          <h2>Price every unit above cost.<br /><em>Charge only what you can prove.</em></h2>
          <p>MarginPulse sits on your Stripe usage billing and checks the two places margin leaks: deals and invoices.</p>
        </div>
        <div className="capability-grid">
          {capabilities.map((item) => (
            <article className="capability-card" key={item.number}>
              <div className="capability-top"><span className="capability-icon">{item.icon}</span><span>{item.number}</span></div>
              <h3>{item.title}</h3>
              <p>{item.description}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="home-variance" id="cost-gap">
        <div className="section-intro">
          <span className="home-eyebrow">THE MARGIN TRAP</span>
          <h2>One flat price.<br /><em>Costs that differ 2 to 3 times.</em></h2>
          <p>{COST_VARIANCE_NOTE}</p>
        </div>
        <div className="variance-grid">
          {COST_DRIVERS.map((d, i) => (
            <article className="variance-card" key={d.title}>
              <span className="variance-num">0{i + 1}</span>
              <h3>{d.title}</h3>
              <p>{d.body}</p>
            </article>
          ))}
        </div>
        <div className="models">
          <h3>Four ways to price around it</h3>
          <div className="models-grid">
            {PRICING_MODELS.map((m) => (
              <article className="model-card" key={m.name}>
                <strong>{m.name}</strong>
                <p>{m.how}</p>
                <small>Best for: {m.fit}</small>
              </article>
            ))}
          </div>
          <div className="weighted-home">
            <h3>Or let MarginPulse weight every event by its cost</h3>
            <p>Turn on <strong>cost-weighted billing</strong> for a plan and set a target gross margin. Each call is reported to Stripe&apos;s meter as the units that earn that margin on its real cost, so an expensive call counts for more than a cheap one. Your price list does not change.</p>
            <div className="weighted-steps">
              <span><strong>1.</strong> Record the real cost of each call</span>
              <span><strong>2.</strong> Pick a target margin, say 60%</span>
              <span><strong>3.</strong> Stripe bills the weighted units</span>
            </div>
            <p className="weighted-eg">Example: a call costing you $0.0312 at a 60% target, priced at $0.002 per 1K tokens, bills as 39,000 tokens, not 40,000.</p>
          </div>
          <p className="models-note">Whichever you choose, report the real cost of each call to Stripe&apos;s meter, not one flat unit. MarginPulse keeps that cost per call and warns you when a customer drops below your floor. Figures are illustrative ranges, not quotes.</p>
        </div>
      </section>

      <section className="home-stripe" id="stripe">
        <div className="section-intro">
          <span className="home-eyebrow">STRIPE + MARGINPULSE</span>
          <h2>Stripe collects the money.<br /><em>MarginPulse checks it is above cost.</em></h2>
          <p>Stripe knows what you charge. It doesn&apos;t know what each minute costs you. MarginPulse adds that side, without replacing your billing.</p>
        </div>
        <div className="stripe-grid">
          <article className="stripe-card">
            <span className="stripe-tag">STRIPE DOES</span>
            <h3>Bills the usage</h3>
            <ul>
              <li><strong>Meters and tiered prices</strong> turn billable minutes into a usage charge, plus a flat platform fee.</li>
              <li><strong>Subscriptions, schedules and coupons</strong> carry plans, plan changes and discounts.</li>
              <li><strong>Invoices, Checkout and the customer portal</strong> collect payment and show history.</li>
              <li><strong>Webhooks</strong> tell MarginPulse when an invoice is created or paid.</li>
            </ul>
          </article>
          <article className="stripe-card stripe-card-accent">
            <span className="stripe-tag">MARGINPULSE ADDS</span>
            <h3>The margin side</h3>
            <ul>
              <li><strong>Real cost per call</strong> (speech-to-text, LLM, text-to-speech, telephony) in a tamper-evident ledger.</li>
              <li><strong>Margin per customer</strong>: your Stripe price minus ledger cost, against a floor you set.</li>
              <li><strong>A deal check before Stripe.</strong> A discount below cost plus the floor never reaches Stripe; an override needs a second finance admin.</li>
              <li><strong>An invoice check against the ledger.</strong> Duplicate or missing minutes hold the invoice, with the difference shown, before it charges.</li>
            </ul>
          </article>
        </div>
      </section>

      <section className="home-connect" id="connect">
        <div className="section-intro">
          <span className="home-eyebrow">CONNECT IN MINUTES</span>
          <h2>Send usage with one API call.<br /><em>Let agents ask, never approve.</em></h2>
          <p>Your backend already knows what each call used. When it ends, send one record with the cost split by component. MarginPulse does the rest.</p>
        </div>
        <div className="connect-grid">
          <article className="connect-card">
            <span className="stripe-tag">VOICE CALLS</span>
            <h3>POST /api/v1/calls</h3>
            <p>One record per finished call. Resending the same <code>call_id</code> is safe. Up to 500 records a request.</p>
            <pre aria-label="Example request to send a call">{CALL_EXAMPLE}</pre>
          </article>
          <article className="connect-card">
            <span className="stripe-tag">TOKENS, REQUESTS, ANYTHING</span>
            <h3>POST /api/v1/usage</h3>
            <p>Same idea for any unit: tokens, requests or your own. Send a quantity and the costs behind it.</p>
            <pre aria-label="Example request to send a usage event">{USAGE_EXAMPLE}</pre>
          </article>
          <article className="connect-card">
            <span className="stripe-tag">SDKS AND AI AGENTS</span>
            <h3>Python, Node and MCP</h3>
            <p>Copy a zero-dependency SDK file (<code>sdk/python</code> or <code>sdk/node</code>) and call <code>record_calls</code>. AI agents use the MCP server:</p>
            <ul>
              <li><code>get_margin</code> reads a customer&apos;s margin</li>
              <li><code>propose_discount</code> and <code>propose_reprice</code> ask for a change, and are checked like any deal</li>
              <li>Agents can propose, never approve. An override needs a human finance admin.</li>
            </ul>
          </article>
        </div>
        <p className="connect-note">Authenticate with an <code>X-API-Key</code> header. Create a key and copy ready-made snippets in <a href="/dashboard/setup">Setup</a>. Each key belongs to one company.</p>
      </section>

      <section className="home-workflow" id="how-it-works">
        <div className="workflow-copy">
          <span className="home-eyebrow">EASY TO INTEGRATE</span>
          <h2>From your first call<br />to a verified invoice.</h2>
          <p>One endpoint, two copy-paste SDKs, and a shadow mode so you can watch before you enforce.</p>
          <a className="workflow-link" href="/dashboard/setup">Open setup <span aria-hidden="true">→</span></a>
        </div>
        <div className="workflow-steps">
          <article><span>1</span><div><h3>Send usage records</h3><p>One record per finished call, request or job, with its cost by component. Resending the same record is safe.</p></div></article>
          <article><span>2</span><div><h3>Start in shadow mode (the default)</h3><p>New workspaces only watch. See which discounts would be blocked and which invoices would be held, without stopping anything.</p></div></article>
          <article><span>3</span><div><h3>Switch to enforce</h3><p>Deals below your floor need an override, and invoices that don&apos;t match your ledger wait for a fix.</p></div></article>
        </div>
      </section>

      <section className="home-faq" id="faq" aria-labelledby="faq-title">
        <div className="faq-heading">
          <span className="home-eyebrow">GOOD QUESTIONS</span>
          <h2 id="faq-title">Before you dive in.</h2>
          <p>A few helpful details about the rules, the numbers and the demo.</p>
        </div>
        <div className="faq-list">
          {faqs.map((item) => (
            <details key={item.question}>
              <summary>{item.question}<span aria-hidden="true">+</span></summary>
              <p>{item.answer}</p>
            </details>
          ))}
        </div>
      </section>

      <section className="home-cta">
        <div><span className="home-eyebrow">MAKE EVERY MINUTE COUNT</span><h2>Start in shadow mode.</h2><p>Connect Stripe, send your first call, and see every customer&apos;s margin within minutes.</p></div>
        <a className="home-button home-button-light" href="/dashboard">Open MarginPulse <span aria-hidden="true">→</span></a>
        <span className="cta-decoration" aria-hidden="true">M</span>
      </section>

      <footer className="home-footer">
        <a className="home-brand" href="#top"><span className="home-brand-mark" aria-hidden="true">M</span><span>MarginPulse</span></a>
        <span>Margin protection for usage-based billing on Stripe.</span>
        <nav className="footer-links" aria-label="Footer">
          <a href="#platform">Platform</a>
          <a href="#how-it-works">How it works</a>
          <a href="#faq">FAQs</a>
          <a href="/dashboard">Dashboard</a>
          <a href="/register">Register</a>
        </nav>
        <a href="#top">Back to top ↑</a>
      </footer>
    </main>
  );
}
