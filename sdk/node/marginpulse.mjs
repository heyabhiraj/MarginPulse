// MarginPulse Node SDK: zero dependencies (Node 18+), copy this file into your project.
// Ingestion is idempotent by call_id, so retries are always safe.

const BATCH_SIZE = 500;
const BACKOFF = [0.5, 1, 2];

export class MarginPulseError extends Error {
  constructor(status, message) {
    super(`MarginPulse API error (${status}): ${message}`);
    this.name = "MarginPulseError";
    this.status = status;
  }
}

const defaultSleep = (seconds) => new Promise((resolve) => setTimeout(resolve, seconds * 1000));

export class MarginPulse {
  #apiKey;

  constructor({
    apiKey,
    baseUrl = "http://localhost:8000",
    maxRetries = 3,
    timeoutMs = 10000,
    fetch: fetchImpl = globalThis.fetch,
    sleep = defaultSleep,
  } = {}) {
    const key = typeof apiKey === "string" ? apiKey.trim() : "";
    if (!key || /[\s\x00-\x1f\x7f]/.test(key)) throw new Error("apiKey must be a non-empty string without whitespace");
    this.#apiKey = key;
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.maxRetries = maxRetries;
    this.timeoutMs = timeoutMs;
    this._fetch = fetchImpl;
    this._sleep = sleep;
  }

  async recordCalls(calls) {
    const results = [];
    for (let i = 0; i < calls.length; i += BATCH_SIZE) {
      results.push(...(await this.#postChunk("/api/v1/calls", "calls", calls.slice(i, i + BATCH_SIZE))));
    }
    return results;
  }

  // Usage events (tokens, requests, minutes or your own unit) with their per-event costs.
  async recordUsage(events) {
    const results = [];
    for (let i = 0; i < events.length; i += BATCH_SIZE) {
      results.push(...(await this.#postChunk("/api/v1/usage", "events", events.slice(i, i + BATCH_SIZE))));
    }
    return results;
  }

  async #postChunk(path, field, chunk) {
    const body = JSON.stringify({ [field]: chunk });
    for (let attempt = 0; ; attempt++) {
      let error;
      let retryAfter = null;
      try {
        const res = await this._fetch(`${this.baseUrl}${path}`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-API-Key": this.#apiKey },
          body,
          signal: AbortSignal.timeout(this.timeoutMs),
        });
        if (res.ok) return (await res.json()).results ?? [];
        const err = new MarginPulseError(res.status, await errorMessage(res));
        if (res.status !== 429 && res.status < 500) throw err;
        if (res.status === 429) {
          const n = Number(res.headers.get("retry-after"));
          if (res.headers.get("retry-after") !== null && Number.isFinite(n)) retryAfter = Math.max(0, n);
        }
        error = err;
      } catch (e) {
        if (e instanceof MarginPulseError && e.status !== undefined && !(e.status === 429 || e.status >= 500)) throw e;
        error = e instanceof MarginPulseError ? e : new MarginPulseError(null, `network error: ${e?.name ?? "Error"}`);
      }
      if (attempt >= this.maxRetries) throw error;
      await this._sleep(retryAfter ?? BACKOFF[Math.min(attempt, BACKOFF.length - 1)]);
    }
  }
}

async function errorMessage(res) {
  try {
    const m = (await res.json())?.error?.message;
    if (typeof m === "string" && m) return m;
  } catch {}
  return res.statusText || "request failed";
}
