import type { Snippet } from "../../../../components/CodeTabs";
import type { Plan, Unit } from "../../../../lib/types";
import { EXAMPLE_QUANTITY, microsToUsdText, type UnitView } from "../../../../lib/units";

/**
 * The README's sentence under the snippets, verbatim (Markdown backticks mark the code spans). Ingestion matches
 * `customer` against the end customer's `external_ref`, so a display name would come back "unknown customer".
 */
export const CUSTOMER_NOTE =
  "`customer` is your reference for the end customer (the `external_ref` you onboarded it with), not its display name.";

/**
 * "Send your first call" snippets — copied verbatim from `sdk/README.md` (a test keeps them identical).
 * Both SDKs are single zero-dependency files: `sdk/python/marginpulse.py` and `sdk/node/marginpulse.mjs`.
 */
export const SNIPPETS: Snippet[] = [
  {
    id: "curl",
    label: "cURL",
    code: `curl -X POST http://localhost:8000/api/v1/calls \\
  -H "X-API-Key: $MARGINPULSE_API_KEY" -H "Content-Type: application/json" \\
  -d '{"calls":[{"call_id":"call_123","customer":"cc_bluefin","started_at":"2026-01-01T10:00:00Z","duration_seconds":187,"costs":{"stt":"0.031","llm":"0.171","tts":"0.140","telephony":"0.047"}}]}'`,
  },
  {
    id: "python",
    label: "Python",
    code: `from marginpulse import MarginPulse

mp = MarginPulse("mp_live_...", base_url="http://localhost:8000")
results = mp.record_calls([{
    "call_id": "call_123",
    "customer": "cc_bluefin",
    "started_at": "2026-01-01T10:00:00Z",
    "duration_seconds": 187,
    "costs": {"stt": "0.031", "llm": "0.171", "tts": "0.140", "telephony": "0.047"},
}])`,
  },
  {
    id: "node",
    label: "Node",
    code: `import { MarginPulse } from "./marginpulse.mjs";

const mp = new MarginPulse({ apiKey: "mp_live_...", baseUrl: "http://localhost:8000" });
const results = await mp.recordCalls([{
  call_id: "call_123",
  customer: "cc_bluefin",
  started_at: "2026-01-01T10:00:00Z",
  duration_seconds: 187,
  costs: { stt: "0.031", llm: "0.171", tts: "0.140", telephony: "0.047" },
}]);`,
  },
];

/** Under the usage snippets: each run is a new event, and a retry of one event never counts twice. */
export const EVENT_NOTE =
  "Each run sends a new `event_id` and the current time, so it records new usage; resending the same `event_id` is safe.";

// --- usage events in the company's own unit (onboarding step 4; sdk/README.md "Usage events") ---------------

/**
 * One event per snippet, the size of the plan editor's example (`EXAMPLE_QUANTITY`: 40,000 tokens, 10,000
 * requests, 100 of a custom unit); minutes send seconds (61 s bill 2 minutes).
 */
const USAGE_QUANTITY: Record<Unit, number> = { ...EXAMPLE_QUANTITY, minutes: 61 };
const BASE_URL = "http://localhost:8000";
const KEY_PLACEHOLDER = "mp_live_...";
/** Ruling S-12: the snippet's cost is ~70% of what its quantity bills, so the first margin reads ~30%. */
const COST_SHARE_PCT = 70;
const LLM_SHARE_PCT = 85;
/** No priced plan yet (Setup before the first plan): $0.03 for the event. */
const FALLBACK_COST_MICROS = 30_000;

export type UsageSnippetInput = {
  view: UnitView;
  /** The end customer's `external_ref` (the company's first customer). */
  customerRef: string;
  /** The company's first plan: its first paid tier prices the snippet's costs (ruling S-12). */
  plan?: Pick<Plan, "tiers"> | null;
  /** A key created just now (shown once); otherwise the README's placeholder / `$MARGINPULSE_API_KEY`. */
  apiKey?: string;
};

/** JSON inside a single-quoted shell argument: close the quote, emit an escaped quote, reopen. */
const shellQuoted = (text: string) => text.replace(/'/g, "'\\''");

/** Billable units for one event's quantity (backend `billable_units`): minutes round seconds up, from 10 s. */
const billable = (view: UnitView, quantity: number) =>
  view.unit === "minutes" ? (quantity < 10 ? 0 : Math.ceil(quantity / 60)) : quantity;

/**
 * Ruling S-12: realistic costs for the snippet's event, `{llm, embedding}` as USD strings (≤ 6 decimals). The total
 * is ~70% of what the event's quantity costs at the first plan's first paid tier price, split 85% / 15%.
 */
export function snippetCosts(view: UnitView, quantity: number, plan?: Pick<Plan, "tiers"> | null): { llm: string; embedding: string } {
  const price = plan?.tiers.find((t) => t.unit_amount_micros > 0)?.unit_amount_micros;
  const total = price
    ? Math.round((COST_SHARE_PCT * billable(view, quantity) * price) / (100 * view.per))
    : FALLBACK_COST_MICROS;
  const llm = Math.round((total * LLM_SHARE_PCT) / 100);
  return { llm: microsToUsdText(llm), embedding: microsToUsdText(total - llm) };
}

/** Shell: a new id and the current UTC time each time the command runs (I-2). */
const SH_EVENT_ID = `evt_'"$(date +%s)"'_'"$RANDOM"'`;
const SH_NOW = `'"$(date -u +%Y-%m-%dT%H:%M:%SZ)"'`;

/**
 * cURL, Python and Node for `POST /api/v1/usage` in the company's unit, in the shape of sdk/README.md's "Usage
 * events" section (same base URL, constructor and call). `event_id` and `occurred_at` are computed when the
 * snippet runs (I-2): a copy made before the first customer existed still lands in the current period, and running
 * it again records new usage instead of a duplicate. Strings go through `JSON.stringify`, which is also a valid
 * Python and JavaScript string literal.
 */
export function usageSnippets({ view, customerRef, plan, apiKey }: UsageSnippetInput): Snippet[] {
  const quantity = USAGE_QUANTITY[view.unit] ?? 1;
  const what = view.unit === "minutes" ? "seconds" : view.plural;
  const costs = snippetCosts(view, quantity, plan);
  const lit = JSON.stringify;
  const json = (value: unknown) => shellQuoted(JSON.stringify(value));
  const body = `{"events":[{"event_id":"${SH_EVENT_ID}","customer":${json(customerRef)},"occurred_at":"${SH_NOW}","quantity":${quantity},"costs":${json(costs)}}]}`;
  return [
    {
      id: "curl",
      label: "cURL",
      code: `curl -X POST ${BASE_URL}/api/v1/usage \\
  -H "X-API-Key: ${apiKey ?? "$MARGINPULSE_API_KEY"}" -H "Content-Type: application/json" \\
  -d '${body}'`,
    },
    {
      id: "python",
      label: "Python",
      code: `import random, time
from datetime import datetime, timezone

from marginpulse import MarginPulse

mp = MarginPulse(${lit(apiKey ?? KEY_PLACEHOLDER)}, base_url="${BASE_URL}")
results = mp.record_usage([{
    "event_id": f"evt_{int(time.time())}_{random.randint(1000, 9999)}",
    "customer": ${lit(customerRef)},
    "occurred_at": datetime.now(timezone.utc).isoformat(),
    "quantity": ${quantity},  # ${what}
    "costs": {"llm": ${lit(costs.llm)}, "embedding": ${lit(costs.embedding)}},
}])`,
    },
    {
      id: "node",
      label: "Node",
      code: `import { MarginPulse } from "./marginpulse.mjs";

const mp = new MarginPulse({ apiKey: ${lit(apiKey ?? KEY_PLACEHOLDER)}, baseUrl: "${BASE_URL}" });
const results = await mp.recordUsage([{
  event_id: \`evt_\${Date.now()}_\${Math.floor(Math.random() * 10000)}\`,
  customer: ${lit(customerRef)},
  occurred_at: new Date().toISOString(),
  quantity: ${quantity}, // ${what}
  costs: { llm: ${lit(costs.llm)}, embedding: ${lit(costs.embedding)} },
}]);`,
    },
  ];
}
