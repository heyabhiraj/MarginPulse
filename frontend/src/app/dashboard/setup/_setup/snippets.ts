import type { Snippet } from "../../../../components/CodeTabs";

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
  -d '{"calls":[{"call_id":"call_123","customer":"Bluefin Health","started_at":"2026-01-01T10:00:00Z","duration_seconds":187,"costs":{"stt":"0.031","llm":"0.171","tts":"0.140","telephony":"0.047"}}]}'`,
  },
  {
    id: "python",
    label: "Python",
    code: `from marginpulse import MarginPulse

mp = MarginPulse("mp_live_...", base_url="http://localhost:8000")
results = mp.record_calls([{
    "call_id": "call_123",
    "customer": "Bluefin Health",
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
  customer: "Bluefin Health",
  started_at: "2026-01-01T10:00:00Z",
  duration_seconds: 187,
  costs: { stt: "0.031", llm: "0.171", tts: "0.140", telephony: "0.047" },
}]);`,
  },
];
