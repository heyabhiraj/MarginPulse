# MarginPulse SDKs

Send one record per finished phone call. No install needed: copy `sdk/python/marginpulse.py` or `sdk/node/marginpulse.mjs` into your project (both are zero-dependency; Python 3.9+, Node 18+).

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
