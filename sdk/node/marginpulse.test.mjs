import { test } from "node:test";
import assert from "node:assert/strict";
import { MarginPulse, MarginPulseError, llmUsageFromAnthropic, llmUsageFromGemini, llmUsageFromOpenAI } from "./marginpulse.mjs";

const rec = (i) => ({ call_id: `c${i}`, customer: "x", started_at: "2026-01-01T00:00:00Z", duration_seconds: 60,
  costs: { stt: "0.01", llm: "0.01", tts: "0.01", telephony: "0.01" } });
const json = (status, body, headers = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
const okBody = (req) => ({ results: req.calls.map((c) => ({ call_id: c.call_id, status: "accepted", billable_minutes: 1, error: null })) });

function fakeFetch(script) {
  const requests = [];
  const fn = async (url, init) => {
    const body = JSON.parse(init.body);
    requests.push({ url, init, body });
    return script(requests.length - 1, body);
  };
  fn.requests = requests;
  return fn;
}

test("retries 503 and chunks at 500", async () => {
  const f = fakeFetch((n, b) => (n === 0 ? json(503, {}) : json(200, okBody(b))));
  const sleeps = [];
  const mp = new MarginPulse({ apiKey: "k", baseUrl: "http://x/", fetch: f, sleep: async (s) => sleeps.push(s) });
  const results = await mp.recordCalls(Array.from({ length: 1001 }, (_, i) => rec(i)));
  assert.equal(results.length, 1001);
  assert.deepEqual(f.requests.map((r) => r.body.calls.length), [500, 500, 500, 1]);
  assert.equal(f.requests[0].url, "http://x/api/v1/calls");
  assert.equal(f.requests[0].init.headers["X-API-Key"], "k");
  assert.deepEqual(sleeps, [0.5]);
});

test("401 throws MarginPulseError without key", async () => {
  const f = fakeFetch(() => json(401, { error: { message: "Invalid API key" } }));
  const mp = new MarginPulse({ apiKey: "secret-key-123", fetch: f, sleep: async () => {} });
  await assert.rejects(() => mp.recordCalls([rec(1)]), (e) => {
    assert.ok(e instanceof MarginPulseError);
    assert.equal(e.status, 401);
    assert.match(e.message, /Invalid API key/);
    assert.ok(!e.message.includes("secret-key-123"));
    return true;
  });
  assert.equal(f.requests.length, 1);
});

test("Retry-After honoured", async () => {
  const f = fakeFetch((n, b) => (n === 0 ? json(429, {}, { "retry-after": "3" }) : json(200, okBody(b))));
  const sleeps = [];
  const mp = new MarginPulse({ apiKey: "k", fetch: f, sleep: async (s) => sleeps.push(s) });
  await mp.recordCalls([rec(1)]);
  assert.deepEqual(sleeps, [3]);
});

test("empty list makes no request; network errors retried then give up", async () => {
  const f = fakeFetch(() => json(200, {}));
  const mp = new MarginPulse({ apiKey: "k", fetch: f });
  assert.deepEqual(await mp.recordCalls([]), []);
  assert.equal(f.requests.length, 0);

  let calls = 0;
  const bad = async () => { calls++; throw new TypeError("fetch failed"); };
  const sleeps = [];
  const mp2 = new MarginPulse({ apiKey: "k", fetch: bad, sleep: async (s) => sleeps.push(s) });
  await assert.rejects(() => mp2.recordCalls([rec(1)]));
  assert.equal(calls, 4);
  assert.deepEqual(sleeps, [0.5, 1, 2]);
});

test("apiKey is trimmed, bad keys rejected without echo, network errors never leak key", async () => {
  const f = fakeFetch((n, b) => json(200, okBody(b)));
  await new MarginPulse({ apiKey: "abc123\n", fetch: f }).recordCalls([rec(1)]);
  assert.equal(f.requests[0].init.headers["X-API-Key"], "abc123");
  assert.throws(() => new MarginPulse({ apiKey: "abc\n123" }), (e) => !e.message.includes("abc"));
  assert.throws(() => new MarginPulse({ apiKey: "  " }));
  const bad = async () => { throw new TypeError("failed for secret-key-123"); };
  const mp = new MarginPulse({ apiKey: "secret-key-123", fetch: bad, sleep: async () => {} });
  await assert.rejects(() => mp.recordCalls([rec(1)]), (e) => !e.message.includes("secret-key-123"));
});

test("recordUsage chunks and posts to /api/v1/usage", async () => {
  const ev = (i) => ({ event_id: `e${i}`, customer: "x", occurred_at: "2026-01-01T00:00:00Z", quantity: 1000, costs: { llm: "0.01" } });
  const f = fakeFetch((n, b) => (n === 0 ? json(503, {}) : json(200, { results: b.events.map((e) => ({ event_id: e.event_id, status: "accepted", billable_units: 1000, error: null })) })));
  const mp = new MarginPulse({ apiKey: "k", baseUrl: "http://x/", fetch: f, sleep: async () => {} });
  const results = await mp.recordUsage(Array.from({ length: 1001 }, (_, i) => ev(i)));
  assert.equal(results.length, 1001);
  assert.deepEqual(f.requests.map((r) => r.body.events.length), [500, 500, 500, 1]);
  assert.ok(f.requests.every((r) => r.url === "http://x/api/v1/usage"));
  assert.deepEqual(await mp.recordUsage([]), []);
});

test("llm usage helpers normalise each provider", () => {
  assert.deepEqual(
    llmUsageFromOpenAI({ model: "gpt-x", usage: { prompt_tokens: 1000, completion_tokens: 50, prompt_tokens_details: { cached_tokens: 400 } } }),
    { provider: "openai", model: "gpt-x", input_tokens: 600, output_tokens: 50, cached_input_tokens: 400 });
  assert.deepEqual(
    llmUsageFromAnthropic({ model: "claude-x", usage: { input_tokens: 100, cache_creation_input_tokens: 20, cache_read_input_tokens: 300, output_tokens: 40 } }),
    { provider: "anthropic", model: "claude-x", input_tokens: 120, output_tokens: 40, cached_input_tokens: 300 });
  assert.deepEqual(
    llmUsageFromGemini({ usageMetadata: { promptTokenCount: 900, cachedContentTokenCount: 100, candidatesTokenCount: 30, thoughtsTokenCount: 20 } }, "gemini-x"),
    { provider: "gemini", model: "gemini-x", input_tokens: 800, output_tokens: 50, cached_input_tokens: 100 });
});
