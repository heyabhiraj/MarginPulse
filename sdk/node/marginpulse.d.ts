export interface CallRecord {
  call_id: string;
  customer: string;
  /** ISO 8601 with timezone, e.g. "2026-01-01T00:00:00Z" */
  started_at: string;
  duration_seconds: number;
  /** USD per component, as strings or numbers */
  costs: { stt: string | number; llm: string | number; tts: string | number; telephony: string | number };
  attributes?: Record<string, unknown>;
}

export interface CallResult {
  call_id: string;
  status: "accepted" | "duplicate" | "rejected";
  billable_minutes: number | null;
  error: string | null;
}

export interface UsageEvent {
  event_id: string;
  customer: string;
  /** ISO 8601 with timezone, e.g. "2026-01-01T00:00:00Z" */
  occurred_at: string;
  /** Your unit's quantity (seconds when your unit is minutes); a non-negative integer */
  quantity: number;
  /** USD per cost component (1-10 names matching [a-z0-9_]{1,32}), as strings or numbers */
  costs: Record<string, string | number>;
  attributes?: Record<string, unknown>;
}

export interface UsageResult {
  event_id: string;
  status: "accepted" | "duplicate" | "rejected";
  billable_units: number | null;
  error: string | null;
}

export interface MarginPulseOptions {
  apiKey: string;
  baseUrl?: string;
  maxRetries?: number;
  timeoutMs?: number;
  fetch?: typeof fetch;
  sleep?: (seconds: number) => Promise<void>;
}

export class MarginPulseError extends Error {
  status: number | null;
  constructor(status: number | null, message: string);
}

export class MarginPulse {
  constructor(options: MarginPulseOptions);
  readonly baseUrl: string;
  recordCalls(calls: CallRecord[]): Promise<CallResult[]>;
  recordUsage(events: UsageEvent[]): Promise<UsageResult[]>;
}
