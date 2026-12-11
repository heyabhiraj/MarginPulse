/**
 * API fixtures for the Margin Pulse (S1) and Customer detail (S2) tests: the worked examples from the product
 * spec §3 (Bluefin Health, Lantern Retail, Northwind Insurance) plus a customer with no usage yet (ruling R-13).
 */
import { vi } from "vitest";

import type { Deal, MarginDetail, MarginList, MarginSnapshot } from "../../../lib/types";

export const bluefin: MarginSnapshot = {
  end_customer_id: "ec_bluefin",
  external_ref: "cc_bluefin",
  name: "Bluefin Health",
  country: "US",
  plan_key: "standard",
  minutes: 40120,
  revenue_cents: 471200,
  cost_micros: 5_015_000_000,
  price_micros_per_min: 117_447,
  cost_micros_per_min: 125_000,
  margin_bps: -643,
  status: "below_floor",
  cost_mix_micros_per_min: { stt: 10_000, llm: 55_000, tts: 45_000, telephony: 15_000 },
};

export const lantern: MarginSnapshot = {
  end_customer_id: "ec_lantern",
  external_ref: "cc_lantern",
  name: "Lantern Retail",
  country: "US",
  plan_key: "standard",
  minutes: 60050,
  revenue_cents: 660450,
  cost_micros: 2_702_250_000,
  price_micros_per_min: 109_983,
  cost_micros_per_min: 45_000,
  margin_bps: 5908,
  status: "healthy",
  cost_mix_micros_per_min: { stt: 7_000, llm: 12_000, tts: 15_000, telephony: 11_000 },
};

export const northwind: MarginSnapshot = {
  end_customer_id: "ec_northwind",
  external_ref: "cc_northwind",
  name: "Northwind Insurance",
  country: "GB",
  plan_key: "standard",
  minutes: 18010,
  revenue_cents: 250100,
  cost_micros: 990_550_000,
  price_micros_per_min: 138_867,
  cost_micros_per_min: 55_000,
  margin_bps: 6039,
  status: "healthy",
  cost_mix_micros_per_min: { stt: 8_000, llm: 20_000, tts: 15_000, telephony: 12_000 },
};

/** R-13: no calls yet — null price, cost and margin. */
export const harbor: MarginSnapshot = {
  end_customer_id: "ec_harbor",
  external_ref: "cc_harbor",
  name: "Harbor Telecare",
  country: "GB",
  plan_key: "standard",
  minutes: 0,
  revenue_cents: 50000,
  cost_micros: 0,
  price_micros_per_min: null,
  cost_micros_per_min: null,
  margin_bps: null,
  status: "no_usage",
  cost_mix_micros_per_min: { stt: 0, llm: 0, tts: 0, telephony: 0 },
};

export function marginList(customers: MarginSnapshot[], overrides: Partial<MarginList> = {}): MarginList {
  const withUsage = customers.filter((c) => c.status !== "no_usage");
  const revenue = customers.reduce((s, c) => s + c.revenue_cents, 0);
  const cost = customers.reduce((s, c) => s + c.cost_micros, 0);
  return {
    customers,
    totals: {
      minutes: customers.reduce((s, c) => s + c.minutes, 0),
      revenue_cents: revenue,
      cost_micros: cost,
      margin_bps: withUsage.length ? 3698 : null,
      below_floor_count: customers.filter((c) => c.status === "below_floor").length,
    },
    policy: { floor_bps: 2500, enforcement_mode: "enforce" },
    period: { start: 1797033600, end: 1799712000 },
    latest_calls: withUsage.length
      ? [
          // Offset-less on purpose: SQLite hands back naive datetimes and the API sends them as-is (UTC).
          { call_id: "call_00412", customer: "Bluefin Health", started_at: "2026-12-10T14:02:00", billable_minutes: 11, cost_total_micros: 1_375_000 },
          { call_id: "call_00411", customer: "Lantern Retail", started_at: "2026-12-10T14:01:00+00:00", billable_minutes: 3, cost_total_micros: 135_000 },
        ]
      : [],
    ...overrides,
  };
}

export const blockedDeal: Deal = {
  id: "deal_1",
  end_customer_id: "ec_bluefin",
  customer: "Bluefin Health",
  kind: "discount",
  params: { percent_off: 10, duration: "once" },
  status: "blocked",
  requested_by: "sales@aurva.example",
  requester_kind: "user",
  decision: null,
  approver: null,
  override_reason: null,
  stripe_object_id: null,
  last_error: null,
  effective_at: null,
  notice_due_at: null,
  created_at: "2026-12-12T10:00:00+00:00",
};

export const scheduledDeal: Deal = {
  ...blockedDeal,
  id: "deal_2",
  kind: "reprice",
  params: { plan_key: "premium" },
  status: "applied",
  requester_kind: "agent",
  requested_by: "agent:mcp",
  stripe_object_id: "sub_sched_123",
  effective_at: 1799712000,
  notice_due_at: 1798502400,
};

export function marginDetail(snapshot: MarginSnapshot, overrides: Partial<MarginDetail> = {}): MarginDetail {
  return {
    ...snapshot,
    // Ruling R-44: the detail payload carries the policy and the Stripe customer id.
    stripe_customer_id: `cus_Qb7${snapshot.external_ref.replace(/^cc_/, "")}`,
    policy: { floor_bps: 2500, at_risk_band_bps: 500, enforcement_mode: "enforce" },
    basis: { micros_per_min: 125_000, minutes: 40120, source: "trailing_30d" },
    min_price_micros_per_min: 166_667,
    recent_calls: [
      // Offset-less on purpose (SQLite's naive datetime, UTC); the next call carries an explicit offset.
      { call_id: "call_00412", started_at: "2026-12-10T14:02:00", duration_seconds: 652, billable_minutes: 11, cost_total_micros: 1_375_000 },
      { call_id: "call_00398", started_at: "2026-12-10T13:55:00+00:00", duration_seconds: 75, billable_minutes: 2, cost_total_micros: 250_000 },
    ],
    deals: [blockedDeal, scheduledDeal],
    ...overrides,
  };
}

type Route = { status?: number; body: unknown } | (() => { status?: number; body: unknown });

/** Stub `fetch` by path; unknown paths answer Starlette's bare 404. Returns the mock for call assertions. */
export function mockApi(routes: Record<string, Route>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).replace(/\?.*$/, "");
    const entry = routes[path];
    const route = typeof entry === "function" ? entry() : entry ?? { status: 404, body: { detail: "Not Found" } };
    const status = route.status ?? 200;
    return { ok: status < 400, status, headers: new Headers(), json: async () => route.body };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** Answers each call with the next body in `bodies`, then keeps answering with the last one. */
export function sequence(bodies: unknown[]): () => { body: unknown } {
  let i = 0;
  return () => ({ body: bodies[Math.min(i++, bodies.length - 1)] });
}
