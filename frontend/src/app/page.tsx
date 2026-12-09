const faqs = [
  {
    question: "What does MarginPulse help me understand?",
    answer: "MarginPulse brings customer revenue, usage, and variable costs together so you can see contribution margin and spot accounts that may need a closer look.",
  },
  {
    question: "Can I use my own customer data?",
    answer: "Yes. Sign in to the dashboard and upload a CSV with the required customer, revenue, cost, and usage columns. The dashboard shows validation issues before you interpret the results.",
  },
  {
    question: "Does the pricing simulator predict churn?",
    answer: "No. It estimates the effect of a price change while holding usage and costs constant. It does not model churn, demand elasticity, or customer behavior.",
  },
  {
    question: "Is the sample data real?",
    answer: "No. The example figures are illustrative only. Connect your own data to explore your actual customer economics.",
  },
];

const capabilities = [
  {
    number: "01",
    title: "See margin by customer",
    description: "Bring revenue and variable costs into one view, with contribution margin and per-usage unit economics.",
    icon: "↗",
  },
  {
    number: "02",
    title: "Find where costs add up",
    description: "Surface negative margins, high cost-to-revenue accounts, and the categories behind your spend.",
    icon: "⌁",
  },
  {
    number: "03",
    title: "Explore pricing scenarios",
    description: "Model a price adjustment against current usage and costs, with assumptions kept clear.",
    icon: "＋",
  },
];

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
          <a href="#how-it-works">How it works</a>
          <a href="#faq">FAQs</a>
        </nav>
        <a className="home-nav-cta" href="/dashboard">Open dashboard <span aria-hidden="true">↗</span></a>
      </header>

      <section className="home-hero" id="top">
        <div className="hero-copy">
          <span className="home-eyebrow"><i /> PROFITABILITY, IN FOCUS</span>
          <h1>Know what every customer <em>actually earns.</em></h1>
          <p className="hero-description">
            Connect revenue, usage, and delivery costs to understand customer-level margins—and make your next pricing decision with more clarity.
          </p>
          <div className="hero-actions">
            <a className="home-button home-button-dark" href="/dashboard">Explore the dashboard <span aria-hidden="true">→</span></a>
            <a className="hero-secondary" href="#platform">See how it works <span aria-hidden="true">↓</span></a>
          </div>
          <p className="hero-note"><span aria-hidden="true">✳</span> Start with a sample view. Bring your own customer CSV when you’re ready.</p>
        </div>

        <div className="hero-visual" aria-label="Illustrative customer margin dashboard preview">
          <div className="visual-orbit orbit-one" />
          <div className="visual-orbit orbit-two" />
          <div className="preview-card">
            <div className="preview-top">
              <div><span className="preview-kicker">CUSTOMER ECONOMICS</span><strong>Margin overview</strong></div>
              <span className="preview-menu">···</span>
            </div>
            <div className="preview-metrics">
              <div><span>Revenue</span><strong>$43,600</strong><small>Across 5 customers</small></div>
              <div><span>Contribution margin</span><strong className="preview-green">$21,850</strong><small>Illustrative sample</small></div>
            </div>
            <div className="preview-chart">
              <div className="chart-label"><span>Margin by customer</span><span>Sample data</span></div>
              <div className="chart-bars" aria-hidden="true">
                <i style={{ height: "55%" }} /><i style={{ height: "73%" }} /><i className="bar-highlight" style={{ height: "34%" }} /><i style={{ height: "88%" }} /><i style={{ height: "68%" }} />
              </div>
              <div className="chart-axis"><span>Northstar</span><span>Orbit</span><span>Acme</span><span>Beacon</span><span>Cloud</span></div>
            </div>
            <div className="preview-insight"><span className="insight-mark">↗</span><span><strong>One account needs a closer look</strong><small>Illustrative margin signal · explore your data</small></span><span className="insight-arrow">→</span></div>
          </div>
          <div className="visual-caption"><span className="caption-dot" /> A clearer view of customer profitability</div>
        </div>
      </section>

      <section className="home-proof" aria-label="Product principles">
        <span>BUILT FOR USAGE-BASED BUSINESSES</span>
        <div><i>◈</i> Customer-level economics</div>
        <div><i>⌁</i> Transparent assumptions</div>
        <div><i>◎</i> Your data, your decisions</div>
      </section>

      <section className="home-platform" id="platform">
        <div className="section-intro">
          <span className="home-eyebrow">A BETTER VIEW OF THE BUSINESS</span>
          <h2>Revenue tells you what came in.<br /><em>Margin tells you what stayed.</em></h2>
          <p>Get a practical, customer-by-customer view of the costs behind your growth.</p>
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

      <section className="home-workflow" id="how-it-works">
        <div className="workflow-copy">
          <span className="home-eyebrow">SIMPLE BY DESIGN</span>
          <h2>From customer data<br />to a clearer next step.</h2>
          <p>Start with the numbers you already have. MarginPulse organizes the basics into a view your team can use.</p>
          <a className="workflow-link" href="/dashboard">Go to the dashboard <span aria-hidden="true">→</span></a>
        </div>
        <div className="workflow-steps">
          <article><span>1</span><div><h3>Bring in your data</h3><p>Upload a customer CSV with revenue, usage, and cost categories.</p></div></article>
          <article><span>2</span><div><h3>Understand the picture</h3><p>Review contribution margins, unit economics, and cost signals.</p></div></article>
          <article><span>3</span><div><h3>Explore what could change</h3><p>Try a pricing scenario and see the assumptions behind the estimate.</p></div></article>
        </div>
      </section>

      <section className="home-faq" id="faq" aria-labelledby="faq-title">
        <div className="faq-heading">
          <span className="home-eyebrow">GOOD QUESTIONS</span>
          <h2 id="faq-title">Before you dive in.</h2>
          <p>A few helpful details about the numbers and the product.</p>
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
        <div><span className="home-eyebrow">MAKE MARGIN VISIBLE</span><h2>Start with a clearer picture.</h2><p>Explore the sample dashboard, then bring in your own customer data.</p></div>
        <a className="home-button home-button-light" href="/dashboard">Open MarginPulse <span aria-hidden="true">→</span></a>
        <span className="cta-decoration" aria-hidden="true">M</span>
      </section>

      <footer className="home-footer">
        <a className="home-brand" href="#top"><span className="home-brand-mark" aria-hidden="true">M</span><span>MarginPulse</span></a>
        <span>Customer profitability, made clearer.</span>
        <a href="#top">Back to top ↑</a>
      </footer>
    </main>
  );
}
