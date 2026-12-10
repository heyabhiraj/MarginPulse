import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatusPill } from "../StatusPill";
import { MarginBar } from "../MarginBar";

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
