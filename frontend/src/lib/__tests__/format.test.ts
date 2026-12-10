import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { clock, pct, toDate, usd, usdPerMin } from "../../lib/format";

describe("format", () => {
  it("formats money and margins", () => {
    expect(usd(471200)).toBe("$4,712.00");
    expect(usdPerMin(166667)).toBe("$0.167");
    expect(pct(-643)).toBe("−6.4%");
    expect(pct(null)).toBe("—");
  });
});

describe("toDate", () => {
  // A viewer east of UTC, so an offset-less string read as local time would land 5½ hours early.
  const savedTz = process.env.TZ;
  beforeAll(() => {
    process.env.TZ = "Asia/Kolkata";
  });
  afterAll(() => {
    if (savedTz === undefined) delete process.env.TZ;
    else process.env.TZ = savedTz;
  });

  const NOON_UTC = Date.UTC(2026, 11, 10, 14, 2, 0);

  it("reads an ISO string without an offset as UTC (SQLite's naive datetimes)", () => {
    expect(toDate("2026-12-10T14:02:00").getTime()).toBe(NOON_UTC);
    expect(toDate("2026-12-10T14:02:00.123456").getTime()).toBe(NOON_UTC + 123);
    expect(toDate("2026-12-10 14:02:00").getTime()).toBe(NOON_UTC);
    expect(clock("2026-12-10T14:02:00")).toBe("19:32");
  });

  it("keeps an explicit Z or offset", () => {
    expect(toDate("2026-12-10T14:02:00Z").getTime()).toBe(NOON_UTC);
    expect(toDate("2026-12-10T14:02:00+00:00").getTime()).toBe(NOON_UTC);
    expect(toDate("2026-12-10T19:32:00+05:30").getTime()).toBe(NOON_UTC);
    expect(toDate("2026-12-10T09:02:00-05:00").getTime()).toBe(NOON_UTC);
  });

  it("reads unix seconds and passes Dates through", () => {
    expect(toDate(NOON_UTC / 1000).getTime()).toBe(NOON_UTC);
    const d = new Date(NOON_UTC);
    expect(toDate(d)).toBe(d);
  });
});
