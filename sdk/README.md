# MarginPulse SDKs

Send one record per finished phone call (`record_calls`), or one usage event per unit of work in your own unit with `record_usage` (below). No install needed: copy `sdk/python/marginpulse.py` or `sdk/node/marginpulse.mjs` into your project (both are zero-dependency; Python 3.9+, Node 18+).

## cURL

```bash
curl -X POST http://localhost:8000/api/v1/calls \
  -H "X-API-Key: $MARGINPULSE_API_KEY" -H "Content-Type: application/json" \
  -d '{"calls":[{"call_id":"call_123","customer":"cc_bluefin","started_at":"2026-01-01T10:00:00Z","duration_seconds":187,"costs":{"stt":"0.031","llm":"0.171","tts":"0.140","telephony":"0.047"}}]}'
```

## Python

```python
from marginpulse import MarginPulse

mp = MarginPulse("mp_live_...", base_url="http://localhost:8000")
results = mp.record_calls([{
    "call_id": "call_123",
    "customer": "cc_bluefin",
    "started_at": "2026-01-01T10:00:00Z",
    "duration_seconds": 187,
    "costs": {"stt": "0.031", "llm": "0.171", "tts": "0.140", "telephony": "0.047"},
}])
```

## Node

```js
import { MarginPulse } from "./marginpulse.mjs";

const mp = new MarginPulse({ apiKey: "mp_live_...", baseUrl: "http://localhost:8000" });
const results = await mp.recordCalls([{
  call_id: "call_123",
  customer: "cc_bluefin",
  started_at: "2026-01-01T10:00:00Z",
  duration_seconds: 187,
  costs: { stt: "0.031", llm: "0.171", tts: "0.140", telephony: "0.047" },
}]);
```

`customer` is your reference for the end customer (the `external_ref` you onboarded it with), not its display name.

Each result is `{call_id, status, billable_minutes, error}` with status `accepted`, `duplicate` or `rejected`.

## Usage events (tokens, requests, minutes or your own unit)

For a company billing in tokens, requests or a custom unit, send usage events with your own cost components (any 1-10 names matching `[a-z0-9_]{1,32}`, USD). `quantity` is a non-negative integer in your unit (seconds if your unit is minutes). `occurred_at` must not be more than 5 minutes in the future. Choose your unit and create a plan first, otherwise the API answers 409.

```bash
curl -X POST http://localhost:8000/api/v1/usage \
  -H "X-API-Key: $MARGINPULSE_API_KEY" -H "Content-Type: application/json" \
  -d '{"events":[{"event_id":"ev_1","customer":"acme_c1","occurred_at":"2026-12-19T10:00:00Z","quantity":40000,"costs":{"llm":"0.0300","embedding":"0.0012"}}]}'
```

```python
results = mp.record_usage([{
    "event_id": "ev_1",
    "customer": "acme_c1",
    "occurred_at": "2026-12-19T10:00:00Z",
    "quantity": 40000,  # tokens
    "costs": {"llm": "0.0300", "embedding": "0.0012"},
}])
```

```js
const results = await mp.recordUsage([{
  event_id: "ev_1",
  customer: "acme_c1",
  occurred_at: "2026-12-19T10:00:00Z",
  quantity: 40000, // tokens
  costs: { llm: "0.0300", embedding: "0.0012" },
}]);
```

Each result is `{event_id, status, billable_units, error}`. Events are idempotent by `event_id` (same data: `duplicate`; different data: `rejected`), and use the same batching, retries and key handling as `record_calls`.

## Send tokens instead of dollars (rate card)

If you don't want to work out the dollars yourself, add your model prices once under **Settings > Costs** (per million tokens), then send the token counts from the model's response as `llm_usage` and leave out `costs.llm`. MarginPulse prices it, and keeps the counts on the call.

```python
from marginpulse import MarginPulse, llm_usage_from_openai   # also _anthropic, _gemini(response, model)

resp = openai_client.chat.completions.create(...)
mp.record_calls([{
    "call_id": "call_123", "customer": "cc_bluefin", "started_at": "2026-01-01T10:00:00Z", "duration_seconds": 187,
    "costs": {"stt": "0.031", "tts": "0.140", "telephony": "0.047"},   # no "llm": it is priced from llm_usage
    "llm_usage": llm_usage_from_openai(resp),
}])
```

```js
import { MarginPulse, llmUsageFromOpenAI } from "./marginpulse.mjs"; // also llmUsageFromAnthropic, llmUsageFromGemini
// ... costs: { stt, tts, telephony }, llm_usage: llmUsageFromOpenAI(resp)
```

`llm_usage` is `{provider, model, input_tokens, output_tokens, cached_input_tokens}`, where `input_tokens` is the non-cached input. A model with no rate is rejected with a message that names it. If you do send `costs.llm`, it wins over the rate card. It works the same on `/usage` events (the cost goes in `costs.llm`).

**Checking against the provider.** Under Settings > Costs a finance admin can connect a read-only **admin key** for OpenAI or Anthropic. MarginPulse then compares what your calls reported (those sent with `llm_usage`) with what the provider says it billed over the last 30 days, and shows the gap. These reports are whole-organization totals, not per call or per end customer, so they check totals only. Gemini has no equivalent cost-report API, so it isn't connected.

## Behaviour

- **Idempotent by `call_id`.** Re-sending a call returns `duplicate` and changes nothing, so retries (yours or the SDK's) never double-bill.
- Lists longer than 500 are split into batches of 500. An empty list sends nothing.
- 429, 5xx and network errors are retried up to 3 times (0.5 s, 1 s, 2 s; `Retry-After` honoured on 429). Other errors raise `MarginPulseError` with `status` and the API's message. The API key is never included in errors.
- **Shadow, then enforce.** Start in shadow mode: margins are tracked and would-be blocks are only recorded. Switch to enforce on the Setup screen once you trust the numbers.

## Tests

```bash
.venv/bin/python -m pytest sdk/python -q
node --test sdk/node
```
