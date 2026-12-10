import { describe, expect, it } from "vitest";
import { pct, usd, usdPerMin } from "../../lib/format";

describe("format", () => {
  it("formats money and margins", () => {
    expect(usd(471200)).toBe("$4,712.00");
    expect(usdPerMin(166667)).toBe("$0.167");
    expect(pct(-643)).toBe("−6.4%");
    expect(pct(null)).toBe("—");
  });
});
