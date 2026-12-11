# MarginPulse Margin Guard — UX & UI Design Spec

**Date:** 2026-12-09 · **Status:** Draft for review · **Companion to:** `2026-12-09-marginpulse-margin-guard-design.md` (product + technical spec)
**Prototype:** `docs/design/prototype.html` (single-file, clickable, fake data)

---

## 0. Design brief

| | |
|---|---|
| **Primary user** | Finance / RevOps lead at a voice-AI vendor that bills US/UK contact centers per minute through Stripe |
| **Their goal** | Know, at any moment, which customers are priced below cost — and be certain no invoice goes out wrong |
| **The one action that matters most** | Act on a customer that is **below the margin floor** (review → reprice/discount via Deal Desk) |
| **Secondary users** | Deal desk / account executive (asks for discounts), integration engineer (sends call records), contact-center buyer (receives a verified invoice) |
| **Where it is used** | Desktop browser daily; projected live at the hackathon showcase (1280×800 at 125% zoom is the design floor) |

Design principle in one line: **show the math, then the verdict.** Every block, hold or warning shows the numbers that produced it, in plain language, before any button.

---

## 1. Personas

### P1 — Finance lead (primary)
- **Context:** Owns gross margin and month-end close. Lives in Stripe Dashboard + spreadsheets. Gets surprised by heavy customers after invoices go out.
- **Jobs:** "Tell me who is below floor *now*." "Approve or refuse exceptions with a paper trail." "Never send an invoice I can't defend."
- **Frustrations today:** Cost data (STT/LLM/TTS/telephony) lives in 4 vendor dashboards; discounts are approved in email; billing bugs reach customers as disputes.
- **Success with MarginPulse:** Opens one screen, sees three customers sorted worst-first, and every held invoice explains itself.
- **Role in product:** `finance_admin` — can approve overrides, apply invoice corrections, release held invoices, change mode.

### P2 — Deal desk / account executive
- **Context:** Negotiates renewals and volume discounts with contact centers; measured on revenue, not margin.
- **Jobs:** "Can I give 30% to close this deal?" — and get an answer in seconds, not a week.
- **Success:** Types a discount, sees **Allowed** or **Blocked** with the reason before submitting; requests an override in one click.
- **Role:** `deal_desk` — can request discounts/plan changes, cannot approve their own override.

### P3 — Integration engineer
- **Context:** Owns the call pipeline (telephony + STT + LLM + TTS). Has 30 minutes for "one more integration".
- **Jobs:** "Give me one endpoint, one payload, tell me it's idempotent."
- **Success:** Copies a snippet from the Setup screen, sends one call, sees "First call received ✓" within seconds.

### P4 — Contact-center buyer (secondary, indirect)
- **Context:** Ops/finance at a US/UK contact center paying per minute.
- **Job:** "Every minute on my invoice is a call that actually happened."
- **Touchpoint:** The Stripe invoice itself (correction lines carry MarginPulse's plain-language description). A buyer portal is out of scope for v1.

---

## 2. Journey map — Finance lead, one billing cycle

| Stage | Doing | Thinking / feeling | MarginPulse touchpoint | Opportunity |
|---|---|---|---|---|
| Day 1–25: Run | Calls flow; nothing to do | "Are we OK?" (anxious, blind) | **Margin Pulse** overview, live | Worst-first sort + floor alert strip |
| Mid-month: Deal | AE asks for 30% off | "Do I trust the AE's spreadsheet?" | **Deal Desk** verdict with math | Live verdict before submit |
| Exception | Strategic logo below floor | "I'll allow it — once — and own it" | Override with reason, two-person | Expires after one invoice |
| Period end | Invoices draft | "Please let nothing be wrong" | **Invoices**: Verifying → Verified → Paid | Hold by default; explain diffs |
| Close | Auditor asks "why?" | "Where's the trail?" | **Audit** timeline, chain verified | Tamper-evident badge, export |

**Demo journey (≈4 min, live, no slides)** — the path every screen is optimised for:
1. *Margin Pulse*: calls stream in; Bluefin Health turns **Below floor** (−6.4%).
2. *Deal Desk*: 30% off for Lantern Retail → **Allowed**. 10% off for Bluefin → **Blocked**, math shown.
3. *Deal Desk*: move Bluefin to Premium plan → **Allowed**, effective next period with 14-day notice (Stripe Subscription Schedule).
4. *Demo console*: "Check Stripe has every minute" ✓ → inject 20 duplicate minutes → advance clock.
5. *Invoices*: Bluefin **Held** (Stripe 40,140 min vs ledger 40,120) → *Apply $2.00 correction* → **Verified** → **Paid** (card ···4242). Others: **Verified → Paid**.
6. *Setup*: new contact center onboarded through Stripe Checkout with test card; appears on Margin Pulse.
7. *Audit*: every step above, chain verified.

---

## 3. Information architecture

```
/dashboard (signed-in shell: sidebar + top bar)
├── Margin Pulse            /dashboard                    ← home, primary
│   └── Customer detail     /dashboard/customers/[id]
├── Deal Desk               /dashboard/deals
├── Invoices                /dashboard/invoices           (drawer: verification detail)
├── Audit                   /dashboard/audit
├── Setup                   /dashboard/setup              (integration quickstart, mode, policy)
├── Quick check (CSV)       /dashboard/import             (original MarginPulse MVP flow, kept)
└── Demo console            drawer, dev builds only (DEMO_CONSOLE=true)
/                           marketing home (existing, copy refreshed)
```

Sidebar order = demo order. Badges: Invoices shows count of **Held**; Margin Pulse shows count of **Below floor**.
Top bar: breadcrumb · period chip ("Period Dec 10 – Jan 10") · mode chip (**Enforcing** / **Shadow**) · live indicator · Demo button (dev) · user + role chip.

---

## 4. Key flows

### F1 — Discount request (P2, with P1 override)
1. Deal Desk → pick customer (prefilled when arriving from a customer row) → **Discount** tab.
2. Enter percent (1–100) and duration (**Next invoice only** / **Every invoice**).
3. Verdict card updates live (debounced 300 ms, dry-run `POST /api/v1/deals/evaluate`): **Allowed** or **Blocked by margin floor**, with the math table.
4. Allowed → **Apply discount** → toast "Coupon applied to Lantern Retail's next invoice · coupon_…".
5. Blocked → **Request override** (P2) creates a pending request → P1 sees it in *Pending approvals* → **Approve once** requires a reason (≥ 10 chars) and a different user → coupon applied to **next invoice only** → audit event.
   - Same user tries to approve own request → button disabled, tooltip "Another finance admin must approve this."

### F2 — Plan change (P1/P2)
1. Deal Desk → **Change plan** tab → choose plan (Standard / Premium) — each plan shows its tiers.
2. Verdict card shows effective price at this customer's 30-day volume and margin after change.
3. **Schedule change** → "Takes effect **Jan 10** (next period). Customer notice due **Dec 27**." Dates come from the customer's Stripe clock.

### F3 — Invoice verification (system, P1 acts only on exceptions)
1. Stripe creates draft invoice → status **Verifying**.
2. Usage still being delivered → **Waiting for usage** (spinner, "3 call batches still on their way to Stripe").
3. Match → **Verified** → MarginPulse finalizes and charges → **Paid** (card brand + last4).
4. Mismatch → **Held** + banner "Nothing is charged until this invoice matches your call ledger."
   - Drawer: stepper + diff table + plain-language cause.
   - P1: **Apply $2.00 correction** (adds a credit line to the draft with explanation) → re-verify → Verified → Paid.
   - P1: **Release without changes** (secondary, requires reason) → Released → Paid.
   - **Recheck** (anyone).

### F4 — First integration (P3)
Setup → step 3 tabs **cURL / Python / Node** → copy → run → step turns ✓ "First call received 2 s ago" → link "See it on Margin Pulse".

---

## 5. Screen specs

Wireframes are low-fidelity; the prototype is the visual reference. Widths assume desktop ≥ 1280.

### S0 — Sign in
```
┌───────────────────────────────┬──────────────────────────────┐
│  (brand gradient panel)       │   Welcome back               │
│  [logomark] MarginPulse       │   Sign in to your workspace  │
│                               │   ┌ ✉ finance@aurva.example     ┐ │
│  Every minute priced above    │   ┌ 🔒 ••••••••••          ┐ │
│  cost. Every invoice          │   ( SIGN IN → )              │
│  verified before it charges.  │   Demo: finance@… / sales@…  │
│   ○  ◇   (2–3 soft shapes)    │                              │
└───────────────────────────────┴──────────────────────────────┘
```
- Split layout (house style). Filled inputs with leading icons; pill primary button with uppercase label.
- Error: inline under form, `role="alert"`: "That email and password don't match."
- Mobile: gradient panel collapses to a 120px header band.

### S1 — Margin Pulse (home)
```
┌ Hero band (gradient) ────────────────────────────────────────────────┐
│ ● Live · updated 2s ago                         Period Dec 10–Jan 10 │
│ Blended margin  37.0%      floor 25% ─────|────────●────             │
│ 118,180 min · $13,818 billed so far · cost $8,708                     │
└──────────────────────────────────────────────────────────────────────┘
┌ ⚠ Bluefin Health is below your 25% floor (−6.4%).  [Review →]     ┐
┌ Minutes ┐ ┌ Revenue (this period) ┐ ┌ Cost ┐ ┌ Below floor ┐
│ 118,180 │ │ $13,818               │ │$8,708│ │ 1 of 3      │
┌ Customers — worst margin first ───────────────────────────── Sort ▾ ┐
│ Customer            Plan     Minutes  Price/min Cost/min Margin           Status       │
│ Bluefin Health US Standard 40,120  $0.117   $0.125  [▬▬|  ] −6.4%  ⛔ Below floor  →│
│ Lantern Retail     US Standard 60,050  $0.110   $0.045  [▬▬▬▬|▬▬] 59.1% ✓ Healthy     →│
│ Northwind Ins.   UK Standard 18,010  $0.139   $0.055  [▬▬▬▬|▬▬▬] 60.4% ✓ Healthy    →│
└──────────────────────────────────────────────────────────────────────┘
┌ Cost per minute by component ───────────┐ ┌ Latest calls ─────────────┐
│ Bluefin ▇▇▇|▇▇▇▇▇▇▇|▇▇▇▇▇|▇▇ $0.125  │ │ 14:02 Bluefin 11m $1.38│
│ Northwind  ▇|▇▇▇|▇▇|▇▇          $0.055  │ │ 14:02 Lantern     3m $0.14│
│ Lantern    ▇|▇▇|▇▇|▇▇           $0.045  │ │ …                         │
│ ■ STT ■ LLM ■ TTS ■ Telephony (legend)  │ └───────────────────────────┘
└─────────────────────────────────────────┘
```
- **Primary action:** the alert strip's **Review →** (goes to Customer detail). Alert strip appears only when ≥ 1 customer is Below floor; At risk customers produce a quieter info strip.
- Table: sticky header, default sort margin ascending, row hover, whole row clickable plus explicit "→" button for keyboard users. Columns hidden < 1024: Plan, Cost/min.
- MarginBar (bullet style): neutral fill, zero axis, dashed floor marker labeled "25%"; value printed at right in text ink. State is carried by the Status pill (icon + label), never by bar color.
- Cost mix: horizontal stacked bars (validated categorical slots 1–4; 2px surface gap between segments; legend always shown; per-segment tooltip "LLM · $0.055/min · 44%"). Contrast relief: segment values available in tooltip **and** in the Customer detail table.
- Live: polls every 3 s; changed numbers get a 600 ms soft highlight; "updated Ns ago" ticks; on API error the live dot turns gray and reads "Paused — retrying in 5s".
- **Empty state:** "No calls yet. Send your first call record and MarginPulse starts tracking margin within seconds." → **Open setup**.
- **Loading:** skeleton rows (3) and tile skeletons; no spinners in tables.

### S2 — Customer detail
```
← Margin Pulse / Bluefin Health                         [Request discount] [Change plan]
US · Standard plan · cus_Q… (opens Stripe) · Subscription active
┌ Why this customer is below floor ────────────────────────────────────┐
│ Cost basis      $0.125/min   trailing 30 days · 40,120 billable min   │
│ Floor           25%                                                   │
│ Lowest price    $0.167/min   = cost ÷ (1 − floor)                     │
│ You charge      $0.117/min   platform fee + tiers at this volume      │
│ Margin          −6.4%   ⛔ Below floor                                │
└──────────────────────────────────────────────────────────────────────┘
┌ Cost per minute ─────────────┐ ┌ Deal history ───────────────────────┐
│ Component   $/min   share    │ │ Dec 12 10% discount  ⛔ Blocked  AE  │
│ STT        0.010    8%       │ │ Dec 12 → Premium     ✓ Scheduled Jan 10│
│ LLM        0.055   44%       │ └─────────────────────────────────────┘
│ TTS        0.045   36%       │
│ Telephony  0.015   12%       │
└──────────────────────────────┘
┌ Recent calls (50) ── call_id · started · duration · billable min · cost ┐
```
- The "Why" card is the reusable **MathCard** component (same one used in Deal Desk).
- Cost table is the accessible table view for the cost-mix chart.

### S3 — Deal Desk
```
┌ New request ────────────────────────┐ ┌ Verdict ───────────────────────────┐
│ Customer  [Bluefin Health ▾]     │ │ ⛔ BLOCKED BY MARGIN FLOOR          │
│ ( Discount | Change plan )          │ │ Bluefin's calls cost $0.125/min │
│ Percent off  [ 10 ]%  ──●────────   │ │ over the last 30 days. At your 25% │
│ Applies to  ( Next invoice | Every )│ │ floor the lowest price you can     │
│                                     │ │ charge is $0.167/min. This discount│
│ Requested by  sales@aurva.example (AE)   │ │ would charge $0.106/min.           │
│                                     │ │ ┌ MathCard ───────────────────────┐ │
│ (  SUBMIT REQUEST  )                │ │ │ cost $0.125 · floor 25% · min … │ │
└─────────────────────────────────────┘ │ └─────────────────────────────────┘ │
                                        │ [Request override]  [Try a plan →]  │
┌ Pending approvals (finance admins) ─┐ └────────────────────────────────────┘
│ Lantern Retail 45% · by sales@ · [Review]│
└─────────────────────────────────────┘
┌ Request history — time · customer · request · verdict · by · Stripe object ┐
```
- Verdict states: **Allowed** (good), **Blocked by margin floor** (critical), **Allowed with override** (warning), **Would be blocked (shadow mode)** (warning, with note "Shadow mode: applied anyway, recorded for review").
- Insufficient data state: "Not enough call history for Bluefin (120 min). Using your default cost of $0.060/min." (info tone; still evaluated).
- Live verdict while typing; the Submit button label mirrors the outcome: **Apply discount** / **Schedule change** / **Request override**.
- Override dialog (finance admin): reason textarea (required, ≥ 10 chars, counter), consequence line "Applies to the next invoice only, then expires." Buttons: **Approve once** (primary) / Cancel. Focus-trapped, Esc closes.
- Agent-originated requests (MCP) show actor chip "AI agent" with robot icon; agents can never see an Approve button.

### S4 — Invoices
```
⚠ 1 invoice held — nothing is charged until it matches your call ledger.
┌ Invoice     Customer           Period          Minutes (Stripe/Ledger) Amount    Status         Margin ┐
│ in_1Q…  Bluefin Health  Dec 10–Jan 10   40,140 / 40,120 ⚠   $4,714   ⏸ Held          −6.4% │
│ in_1Q…  Lantern Retail       Dec 10–Jan 10   60,050 / 60,050     $6,605   ✓ Paid ···4242   59.1% │
│ in_1Q…  Northwind Ins.     Dec 10–Jan 10   18,010 / 18,010     $2,501   ✓ Paid ···4242   60.4% │
└────────────────────────────────────────────────────────────────────────┘
Drawer (right, 480px) — "Bluefin Health · in_1Q…"
  Stepper:  ✓ Usage delivered to Stripe
            ✗ Minutes match     Stripe 40,140 · Ledger 40,120 · +20
            ✗ Amount matches    Stripe $4,214.00 · Expected $4,212.00 · +$2.00 (usage line)
            ○ Finalized   ○ Paid
  Cause:  "Stripe has 20 more minutes than your call ledger. No call record backs them."
  [ APPLY $2.00 CORRECTION ]  [Release without changes]  [Recheck]
  Footnote: "A correction adds a credit line to this draft invoice: 'Correction: 20 unverified
            minutes removed (MarginPulse)'. Your customer sees it on the invoice."
```
- Status set (exact labels): Verifying · Waiting for usage · Verified · Held · Released · Paid · Payment failed · Not checked · Shadow: matches · Shadow: mismatch.
- "Not checked" = non-usage invoices (e.g., first invoice from Checkout); tooltip explains.
- Role gating: correction & release buttons only enabled for finance admins; others see them disabled with reason.

### S5 — Audit
```
Audit trail                                   🔒 Chain verified · 31,642 records [Verify now]
( All | Decisions | Invoices | Calls | Settings )      search…
Today
 14:06  🤖 AI agent proposed 10% discount for Bluefin — Blocked (R1)        ▸ details
 14:07  👤 finance@ approved override for Lantern Retail — "Strategic renewal…"  ▸
 14:09  ⚙ System held invoice in_1Q… — minutes differ by +20                   ▸
```
- Chain badge states: Verified (good) · Broken at record #N (critical, with link) · Checking… .
- Details expand inline (definition list, not raw JSON by default; "View raw" toggle).

### S6 — Setup (integration quickstart)
```
Get MarginPulse running in 4 steps                 Time to first call: 6 min
① Stripe connected            ✓ Test mode · acct_1Q… · meter voice_minutes found
② Pricing plans               ✓ Standard, Premium synced   [Import existing subscriptions]
③ Send your first call        ( cURL | Python | Node )   [Copy]
     mp.calls.record({ call_id, customer, started_at, duration_seconds, costs })
     ⏳ Waiting for your first call…   →   ✓ First call received 2s ago
④ Choose how strict to be     ( Shadow: watch only | Enforce: block & hold )
Policy: floor 25% · notice 14 days · default cost $0.060/min · min history 500 min
Webhooks: ✓ last Stripe event 12s ago
New customer: [Create Checkout link]  → copies a Stripe Checkout URL
```
- Steps are live checks from `GET /api/v1/setup/status`; each failed check says what to fix ("Meter `voice_minutes` not found — run `make stripe-bootstrap`").
- API key shown as prefix only (`mp_live_x7Q…`); full key only at creation (existing behavior).

### S7 — Demo console (drawer, dev only)
```
Demo console                                              [×]
1  Stream a month of calls         [ Start ]   ▓▓▓▓▓░░ 21,400 / 31,600 calls
2  Check Stripe has every minute   [ Check ]   Bluefin ✓ · Lantern ✓ · Northwind ⏳
3  Inject 20 duplicate minutes     [ Inject ]  (Bluefin, bypasses the ledger)
4  Advance clock to period end     [ Advance ] disabled until step 2 is all ✓
5  New customer via Checkout       [ Open ]    opens Stripe Checkout (test card 4242…)
```
- Each step shows its last result line; buttons disable while running; the drawer never covers the Invoices status column at ≥ 1280.

### S8 — Quick check (CSV)
Existing MarginPulse MVP upload/analysis flow, restyled with the new tokens; title "Quick margin check from a CSV". No functional change.

---

## 6. Design system

### 6.1 Tokens (CSS custom properties)
```css
:root{
  /* brand — MarginPulse green family (kept from MVP) */
  --brand-1100:#002f2c; --brand-900:#124b43; --brand-700:#287367; --brand-500:#529486;
  --brand-300:#daf6af; /* pop accent (lime), decorative only */ --brand-100:#eef7e5;
  --brand-gradient: linear-gradient(135deg,#124b43 0%,#287367 55%,#529486 100%);
  /* surfaces & text (AA on white) */
  --canvas:#f7f9f6; --surface:#ffffff; --surface-sunken:#f3f5f2; --line:#e3e9e5;
  --text-primary:#17211f; --text-secondary:#4d5a55; /* 7.0:1 */ --text-muted:#5f6b66; /* 5.6:1 */
  /* status (fixed; always icon + label) */
  --good:#0ca30c; --good-text:#006300; --good-tint:#e9f7e9;
  --warning:#fab219; --warning-text:#7a4b00; --warning-tint:#fff5dc;
  --critical:#d03b3b; --critical-text:#a12727; --critical-tint:#fdecec;
  --neutral:#667085; --neutral-tint:#f2f4f7;
  /* categorical data slots (validated: adjacent CVD ΔE ≥ 9.1, normal ≥ 22.9) */
  --series-1:#2a78d6; /* STT */ --series-2:#eb6834; /* LLM */
  --series-3:#1baf7a; /* TTS */ --series-4:#eda100; /* Telephony */
  /* type */
  --font-display:"Manrope",system-ui,sans-serif; --font-body:"DM Sans",system-ui,sans-serif;
  --fs-12:12px; --fs-14:14px; --fs-16:16px; --fs-20:20px; --fs-24:24px; --fs-32:32px; --fs-40:40px;
  /* spacing (8-pt) */
  --sp-1:4px; --sp-2:8px; --sp-3:12px; --sp-4:16px; --sp-5:24px; --sp-6:32px; --sp-7:48px; --sp-8:64px;
  /* shape & depth */
  --r-sm:8px; --r-md:12px; --r-lg:16px; --r-xl:24px; --r-pill:999px;
  --shadow-card:0 1px 2px rgba(16,24,40,.04),0 12px 32px rgba(18,75,67,.08);
  --shadow-float:0 24px 60px rgba(0,0,0,.10);
  --focus-ring:0 0 0 2px #fff,0 0 0 4px #124b43;
  /* motion */
  --t-fast:150ms; --t-base:200ms; --t-enter:400ms; --ease:cubic-bezier(.2,.8,.2,1);
}
```
- Minimum text size **12px** (captions only); body **14px**; numbers use `font-variant-numeric: tabular-nums`.
- Light theme only in v1 (projector-safe). Dark steps for data slots are documented for later: `#3987e5,#d95926,#199e70,#c98500`.
- Status colors are reserved for state and never used as data series; data series never carry state.

### 6.2 Components (all states required)
| Component | Variants / states |
|---|---|
| **Button** | primary (pill, brand-900, uppercase letter-spaced label), secondary (pill, outline), ghost, danger-secondary; hover (lift 1px), focus (ring), active, disabled (with reason tooltip), loading (spinner + label kept) |
| **StatusPill** | Healthy · At risk · Below floor · Verifying · Waiting for usage · Verified · Held · Released · Paid · Payment failed · Not checked · Shadow: matches · Shadow: mismatch. Icon + label; tint background; text in `*-text` token |
| **MetricTile** | label, value (32px tabular), sub-line; loading skeleton; changed-value highlight |
| **MarginBar** | bullet bar: neutral fill, zero axis, dashed floor marker + label; `role="img"` + `aria-label="Margin −6.4%, floor 25%"` |
| **CostMixBar** | stacked, 4 slots, 2px gaps, 4px rounded ends at both outer ends, legend, hover/focus tooltip per segment |
| **MathCard** | rows: Cost basis · Floor · Lowest price · You charge / Price after change · Margin; verdict pill; source line ("trailing 30 days · 40,120 min" or "default cost") |
| **VerdictCard** | Allowed / Blocked / Allowed with override / Would be blocked (shadow); explanation sentence; actions |
| **DataTable** | sticky header, sort indicators (aria-sort), row hover, row action button, empty, loading skeleton, horizontal scroll < 768 → card list < 640 |
| **Drawer** | right 480px; full-screen sheet < 768; focus trap; Esc; returns focus to invoking row |
| **Stepper** | done / failed / pending / running; used in Invoice drawer and Setup |
| **Toast** | success / error; `role="status"`; auto-dismiss 5s (errors persist until closed) |
| **CodeBlock** | tabs (cURL/Python/Node), copy button with "Copied" feedback |
| **SegmentedControl** | Discount/Change plan; Shadow/Enforce; keyboard arrows |
| **EmptyState / ErrorState** | icon, one sentence, one next action |
| **Logomark** | see 6.3 |

### 6.3 Logomark
A rounded-square badge filled with `--brand-gradient`; inside, a white 2px pulse line (flat → sharp peak → flat) that stays **above** a lime (`--brand-300`) horizontal floor line — "the pulse never drops below the floor". Inline SVG, `width="32" height="32" viewBox="0 0 32 32"`, round caps/joins, 2px stroke. Wordmark "MarginPulse" in Manrope 700, −0.4px tracking. Never initials-in-a-box.

### 6.4 Icons
One stroke icon set (24 grid, 1.75 stroke, round caps/joins), inline SVG with explicit `width`/`height` + `viewBox`, sized in `em`. Needed: pulse, handshake (deals), receipt (invoices), shield-check (audit), plug (setup), table (CSV), check, x, pause, clock, alert-triangle, robot, user, cog, copy, external-link, chevron.

---

## 7. Content & microcopy

- Plain, active, specific. Buttons say what happens: **Apply discount**, **Schedule change**, **Approve once**, **Apply $2.00 correction**, **Release without changes**.
- Money: `$0.125/min` (3 decimals for per-minute, 2 for totals), thousands separators, `−` (U+2212) for negatives.
- Dates: "Jan 10" in tables, "Jan 10, 2027" in sentences; times local with zone on hover.
- Exact templates (product spec §5 defines the numbers):
  - Blocked: "{Customer}'s calls cost {C}/min over the last 30 days. At your {floor}% floor the lowest price you can charge is {Pmin}/min. This {discount|plan} would charge {Peff}/min."
  - Default-cost note: "Not enough call history for {Customer} ({minutes} min). Using your default cost of {C}/min."
  - Held (Stripe > ledger): "Stripe has {n} more minutes than your call ledger. No call record backs them."
  - Held (ledger > Stripe): "Your call ledger has {n} minutes Stripe didn't bill. They may still be on their way."
  - Waiting: "{n} call batches are still on their way to Stripe. Checking again in 30s."
  - Hold banner: "{n} invoice(s) held — nothing is charged until it matches your call ledger."
  - Shadow chip tooltip: "Shadow mode: MarginPulse records what it would block or hold, but doesn't stop anything."

---

## 8. Accessibility (WCAG 2.2 AA)
- Semantic landmarks (`header`, `nav`, `main`, `aside`); one `h1` per page.
- Every status = icon + text; MarginBar and CostMixBar have text equivalents (aria-label + table view).
- Live updates: a single `aria-live="polite"` region announces only **meaningful** changes (a customer crosses the floor, an invoice changes status, a verdict changes) — never every poll.
- Keyboard: all actions reachable; visible focus ring (`--focus-ring`); drawers/dialogs trap focus and restore it; tables sortable with Enter/Space on header buttons.
- Contrast: body ≥ 4.5:1 (tokens above); data colors below 3:1 (aqua, yellow) always have labels/table relief.
- Touch targets ≥ 44px on mobile; `prefers-reduced-motion` disables highlight, pulse and slide animations.

## 9. Responsive
| Width | Layout |
|---|---|
| ≥ 1280 | Sidebar 248px expanded; tables full |
| 1024–1279 | Sidebar 72px icons + tooltips; hide Plan & Cost/min columns |
| 768–1023 | Top bar with menu button; drawer 100% height 480px |
| < 768 | Single column; tables → stacked cards (name, margin bar, status, chevron); drawer → full-screen sheet; primary action bottom-anchored |

## 10. Motion (max 4 kinds per page)
Entrance (cards fade/slide 400ms once) · value-change highlight (600ms) · live dot pulse (2s loop, small, away from text) · drawer/verdict slide (200ms). All off under `prefers-reduced-motion`.

## 11. Presenting mode
`?present=1` (or keyboard `P`): root font 16→18px, hides secondary columns, enlarges hero numbers, hides Demo button label (icon only). Designed for 1280×800 projector at 125% zoom.

## 12. What to build next (post-hackathon)
Buyer portal (invoice preview + line dispute → credit note), dark theme, saved views & CSV export everywhere, per-feature margin (model/voice tier), alert rules to Slack/email.
