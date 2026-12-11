import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(cleanup);
import { StatusPill } from "../StatusPill";
import { MarginBar } from "../MarginBar";
import { CostMixBar, mixParts } from "../CostMixBar";
import { MathCard } from "../MathCard";
import { unitFromSpec } from "../../lib/units";

describe("StatusPill", () => {
  it.each([["below_floor", "Below floor"], ["held", "Held"], ["waiting", "Waiting for usage"], ["shadow_mismatch", "Shadow: mismatch"]])(
    "%s shows its label with an icon", (status, label) => {
      render(<StatusPill status={status as never} />);
      const pill = screen.getByText(label).closest("[data-status]")!;
      expect(pill.querySelector("svg")).not.toBeNull();
    });
});

describe("MarginBar", () => {
  it("has a text equivalent", () => {
    render(<MarginBar marginBps={-643} floorBps={2500} />);
    expect(screen.getByRole("img", { name: "Margin −6.4%, floor 25%" })).toBeTruthy();
  });
});

describe("StatusPill sent", () => {
  it("shows Sent with an icon", () => {
    render(<StatusPill status="sent" />);
    expect(screen.getByText("Sent").closest("[data-status]")!.querySelector("svg")).not.toBeNull();
  });
});

describe("CostMixBar with any component names", () => {
  const legend = () => screen.getByRole("list", { name: "Cost components" }).textContent;

  it("shows the company's own component names, joined with ·", () => {
    render(<CostMixBar mix={{ llm: 5000, embedding: 3000 }} />);
    expect(legend()).toBe("llm · embedding");
  });

  it("keeps Aurva's four voice labels", () => {
    render(<CostMixBar mix={{ stt: 1, llm: 2, tts: 3, telephony: 4 }} />);
    expect(legend()).toBe("STT · LLM · TTS · Telephony");
  });

  it("C1: a token company sending only llm sees just llm, never the voice four", () => {
    const tokens = unitFromSpec({ unit: "tokens", per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" });
    expect(mixParts({ llm: 5000 }, tokens)).toEqual([{ key: "llm", label: "llm", slot: 1 }]);
    render(<CostMixBar mix={{ llm: 5000 }} view={tokens} name="Acme Legal" />);
    expect(legend()).toBe("llm");
    expect(screen.getByRole("img", { name: "Acme Legal cost $0.005/1K tokens: llm $0.005/1K tokens (100%)" })).toBeTruthy();
  });

  it("C1: voice labels stay for minutes (Aurva) and whenever all four voice components are present", () => {
    const tokens = unitFromSpec({ unit: "tokens", per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" });
    expect(mixParts({ llm: 5000 }).map((p) => p.label)).toEqual(["STT", "LLM", "TTS", "Telephony"]);
    expect(mixParts({ stt: 1, llm: 2, tts: 3, telephony: 4 }, tokens).map((p) => p.label)).toEqual(["STT", "LLM", "TTS", "Telephony"]);
    expect(mixParts([{ llm: 1 }, { embedding: 2 }], tokens).map((p) => p.label)).toEqual(["llm", "embedding"]);
  });

  it("colours the first four by index and groups the rest as Other", () => {
    const parts = mixParts({ a: 1, b: 1, c: 1, d: 1, e: 2, f: 3 });
    expect(parts.map((p) => [p.label, p.slot])).toEqual([["a", 1], ["b", 2], ["c", 3], ["d", 4], ["Other", 5]]);
    const { container } = render(<CostMixBar mix={{ a: 1, b: 1, c: 1, d: 1, e: 2, f: 3 }} />);
    const widths = [...container.querySelectorAll<HTMLElement>(".mseg")].map((el) => el.style.width);
    expect(widths).toHaveLength(5);
    expect(parseFloat(widths[4])).toBeCloseTo((5 / 9) * 100, 2);
  });
});

describe("CostMixBar: a component named other", () => {
  it("does not collide with the grouped Other bucket", () => {
    const mix = { other: 4, p: 1, q: 1, r: 1, s: 3 };
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    const { container } = render(<CostMixBar mix={mix} />);
    const keyWarnings = err.mock.calls.filter((c) => String(c[0]).includes("same key"));
    err.mockRestore();
    expect(keyWarnings).toHaveLength(0);
    const parts = mixParts(mix);
    expect(new Set(parts.map((p) => p.key)).size).toBe(parts.length);
    const widths = [...container.querySelectorAll<HTMLElement>(".mseg")].map((el) => parseFloat(el.style.width));
    expect(widths).toHaveLength(5);
    expect(widths[0]).toBeCloseTo(40, 1); // the company's own "other" keeps its own share
    expect(widths[4]).toBeCloseTo(30, 1); // the grouped bucket is only the overflow
    expect(screen.getByRole("list", { name: "Cost components" }).textContent).toBe("other · p · q · r · Other");
  });
});

describe("MathCard per unit", () => {
  it("prices with the unit suffix", () => {
    const view = unitFromSpec({ unit: "tokens", per: 1000, singular: "token", plural: "tokens", price_suffix: "/1K tokens" });
    render(<MathCard view={view} costMicrosPerMin={8000} floorBps={2500} minPriceMicrosPerMin={10667} priceMicrosPerMin={12000} marginBps={3333} />);
    expect(screen.getByText("$0.012/1K tokens")).toBeTruthy();
    expect(screen.getByText("$0.008/1K tokens")).toBeTruthy();
  });
});
