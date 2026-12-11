# MarginPulse Margin Guard

**Your voice agents are priced per minute. Your costs aren't. MarginPulse makes sure no minute is sold below cost and no invoice goes out wrong.**

## Problem
A voice-agent minute costs speech-to-text + LLM + text-to-speech + telephony, and that cost varies 2-3x across customers. The price is a flat per-minute tier table in Stripe. Heavy or premium-voice customers silently turn loss-making, discounts get approved by email with no cost visibility, and duplicate or missing usage events reach buyers as invoice disputes.

## Who pays, and how much
Voice-AI vendors that bill **US and UK contact centers per minute**: seed-to-Series-B voice-agent startups first, Indian voice-AI exporters second. **Price (a hypothesis we are validating with vendors):** 0.5% of the usage revenue MarginPulse governs, $299/month minimum. A vendor billing $200k/month pays about $1,000/month, and it pays for itself by recovering 0.5% of revenue: one blocked under-cost discount or one held duplicate-usage invoice a month.

## How it works
- **R1, margin floor.** Every discount or plan change is priced against the customer's real trailing-30-day cost per minute. If the effective price falls below cost plus the floor, it never reaches Stripe (enforce mode), or is recorded as `would_block` (shadow mode).
- **R4, verified invoices.** Every renewal draft invoice is held first, then compared with the call ledger to the minute and the cent. Match: finalize and charge. Mismatch: stays held with the diff until a finance admin corrects it or releases it with a reason.
- R2: plan changes take effect at the next period boundary with 14 days' notice. R3: a blocked request needs a second finance admin and a written reason; agents can propose but never approve.
- Call ledger and audit trail are hash-chained, and one endpoint proves they are intact.

## Stripe products used
Billing meters, graduated tiered metered prices plus a flat platform fee, Subscriptions, Subscription Schedules, Coupons, Test clocks, Invoices (hold, correct, finalize, pay), Invoice items, Checkout, and Webhooks.

## Five-step demo (fictional vendor Aurva Voice; Bluefin Health, Lantern Retail, Northwind Insurance)
1. Simulate a month of calls: Stripe's meter totals match the ledger for all three contact centers.
2. Deal desk proposes a deep discount for Lantern Retail: R1 blocks or approves it against real cost, and a second finance admin must approve any override.
3. Inject 20 duplicate minutes on Bluefin Health and advance the test clock.
4. Bluefin's renewal invoice is **Held** with the diff, while Lantern's and Northwind's are verified and paid with the test card.
5. Apply the correction (`Correction: 20 unverified minutes removed (MarginPulse)`): Bluefin's invoice is paid, and the audit check shows both chains intact. Onboard Harbor Telecare live via Checkout.

## Enterprise roadmap
SSO (OIDC/SAML) and SCIM; PostgreSQL row-level security per tenant; per-tenant Stripe restricted keys in a KMS; Stripe Connect / OAuth for vendors outside India; streaming ingestion (Kafka/Redpanda) and a columnar store for >10k calls/s; Merkle-batched ledger anchoring; Metronome for enterprise commits and contracts; SOC 2 controls; OpenTelemetry tracing; buyer portal with line disputes leading to credit notes.
