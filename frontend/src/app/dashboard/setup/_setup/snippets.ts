import type { Snippet } from "../../../../components/CodeTabs";
import type { Unit } from "../../../../lib/types";
import type { UnitView } from "../../../../lib/units";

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

// --- usage events in the company's own unit (onboarding step 4; sdk/README.md "Usage events") ---------------

/** One event per snippet: what `quantity` means for each unit (seconds for minutes, else a count of the unit). */
const USAGE_QUANTITY: Record<Unit, number> = { minutes: 61, tokens: 40_000, requests: 1, custom: 1 };
const BASE_URL = "http://localhost:8000";
const KEY_PLACEHOLDER = "mp_live_...";

export type UsageSnippetInput = {
  view: UnitView;
  /** The end customer's `external_ref` (the company's first customer). */
  customerRef: string;
  /** ISO-8601 with an offset; callers pass `new Date().toISOString()` when the snippets render. */
  occurredAt: string;
  /** A key created just now (shown once); otherwise the README's placeholder / `$MARGINPULSE_API_KEY`. */
  apiKey?: string;
};

/** JSON inside a single-quoted shell argument: close the quote, emit an escaped quote, reopen. */
const shellQuoted = (text: string) => text.replace(/'/g, "'\\''");

/**
 * cURL, Python and Node for `POST /api/v1/usage` in the company's unit, in the shape of sdk/README.md's "Usage
 * events" section (same base URL, constructor and call) with one cost component. Strings go through
 * `JSON.stringify`, which is also a valid Python and JavaScript string literal. The `event_id` comes from
 * `occurredAt`, so a snippet generated later is a new event, not a reuse the API would reject.
 */
export function usageSnippets({ view, customerRef, occurredAt, apiKey }: UsageSnippetInput): Snippet[] {
  const quantity = USAGE_QUANTITY[view.unit] ?? 1;
  const what = view.unit === "minutes" ? "seconds" : view.plural;
  const eventId = `ev_${occurredAt.replace(/\D/g, "").slice(0, 17)}`;
  const lit = JSON.stringify;
  const event = { event_id: eventId, customer: customerRef, occurred_at: occurredAt, quantity, costs: { llm: "0.0300" } };
  return [
    {
      id: "curl",
      label: "cURL",
      code: `curl -X POST ${BASE_URL}/api/v1/usage \\
  -H "X-API-Key: ${apiKey ?? "$MARGINPULSE_API_KEY"}" -H "Content-Type: application/json" \\
  -d '${shellQuoted(JSON.stringify({ events: [event] }))}'`,
    },
    {
      id: "python",
      label: "Python",
      code: `from marginpulse import MarginPulse

mp = MarginPulse(${lit(apiKey ?? KEY_PLACEHOLDER)}, base_url="${BASE_URL}")
results = mp.record_usage([{
    "event_id": ${lit(eventId)},
    "customer": ${lit(customerRef)},
    "occurred_at": ${lit(occurredAt)},
    "quantity": ${quantity},  # ${what}
    "costs": {"llm": "0.0300"},
}])`,
    },
    {
      id: "node",
      label: "Node",
      code: `import { MarginPulse } from "./marginpulse.mjs";

const mp = new MarginPulse({ apiKey: ${lit(apiKey ?? KEY_PLACEHOLDER)}, baseUrl: "${BASE_URL}" });
const results = await mp.recordUsage([{
  event_id: ${lit(eventId)},
  customer: ${lit(customerRef)},
  occurred_at: ${lit(occurredAt)},
  quantity: ${quantity}, // ${what}
  costs: { llm: "0.0300" },
}]);`,
    },
  ];
}
