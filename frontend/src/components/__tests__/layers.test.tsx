import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { useEffect, useRef, useState } from "react";
import { afterEach, describe, expect, it } from "vitest";

import { Dialog, Drawer } from "../Drawer";
import { ToastProvider, useToast } from "../Toast";

/** A drawer whose body opens a dialog — the S4 "Release without changes" layout (ruling R-45). */
function Stacked() {
  const [drawer, setDrawer] = useState(false);
  const [dialog, setDialog] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const inner = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button type="button" ref={opener} onClick={() => setDrawer(true)}>
        Open drawer
      </button>
      <Drawer open={drawer} onClose={() => setDrawer(false)} title="Invoice" returnFocus={() => opener.current}>
        <button type="button">First in drawer</button>
        <button type="button" ref={inner} onClick={() => setDialog(true)}>
          Release without changes
        </button>
        <Dialog
          open={dialog}
          onClose={() => setDialog(false)}
          title="Release"
          returnFocus={() => inner.current}
          footer={<button type="button">Confirm</button>}
        >
          <textarea aria-label="Reason" />
        </Dialog>
      </Drawer>
    </>
  );
}

const escape = () => fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
const tab = (shiftKey = false) => fireEvent.keyDown(document.activeElement ?? document.body, { key: "Tab", shiftKey });

afterEach(cleanup);

describe("stacked modal layers (R-45)", () => {
  it("Escape closes only the topmost layer, and focus returns to each opener in turn", () => {
    render(<Stacked />);
    const opener = screen.getByRole("button", { name: "Open drawer" });
    opener.focus();
    fireEvent.click(opener);
    const drawer = screen.getByRole("dialog", { name: "Invoice" });
    const release = within(drawer).getByRole("button", { name: "Release without changes" });
    release.focus();
    fireEvent.click(release);
    const dialog = screen.getByRole("dialog", { name: "Release" });
    expect(dialog.contains(document.activeElement)).toBe(true);

    escape();
    expect(screen.queryByRole("dialog", { name: "Release" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Invoice" })).toBeTruthy();
    expect(document.activeElement).toBe(release);

    escape();
    expect(screen.queryByRole("dialog", { name: "Invoice" })).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it("keeps Tab inside the dialog while it is open over the drawer", () => {
    render(<Stacked />);
    fireEvent.click(screen.getByRole("button", { name: "Open drawer" }));
    const release = screen.getByRole("button", { name: "Release without changes" });
    release.focus();
    fireEvent.click(release);
    const dialog = screen.getByRole("dialog", { name: "Release" });
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    const confirm = within(dialog).getByRole("button", { name: "Confirm" });
    expect(document.activeElement).toBe(reason);

    confirm.focus();
    tab();
    expect(document.activeElement).toBe(reason);
    tab(true);
    expect(document.activeElement).toBe(confirm);
  });

  it("wraps Tab inside a drawer on its own: last control → close button, Shift+Tab from the close button → last (R-49)", () => {
    render(<Stacked />);
    fireEvent.click(screen.getByRole("button", { name: "Open drawer" }));
    const drawer = screen.getByRole("dialog", { name: "Invoice" });
    const close = within(drawer).getByRole("button", { name: "Close" });
    const last = within(drawer).getByRole("button", { name: "Release without changes" });
    expect(document.activeElement).toBe(close);

    last.focus();
    tab();
    expect(document.activeElement).toBe(close);
    tab(true);
    expect(document.activeElement).toBe(last);
    // Focus that escaped the drawer is pulled back to its first control.
    screen.getByRole("button", { name: "Open drawer" }).focus();
    tab();
    expect(document.activeElement).toBe(close);
  });
});

describe("toasts beside an open drawer (M9)", () => {
  /** The app's stylesheet, minus its @imports (web fonts, Tailwind), so jsdom can cascade it. */
  function loadGlobals() {
    const css = readFileSync(resolve(__dirname, "../../app/globals.css"), "utf8").replace(/^@import[^;]*;$/gm, "");
    const style = document.createElement("style");
    style.textContent = css;
    document.head.appendChild(style);
    return () => style.remove();
  }

  function CorrectionToast({ drawer }: { drawer: boolean }) {
    const toast = useToast();
    useEffect(() => {
      toast.show({ title: "Correction applied" });
    }, [toast]);
    return (
      <Drawer open={drawer} onClose={() => undefined} title="Invoice" footer={<button type="button">Apply</button>}>
        <p>body</p>
      </Drawer>
    );
  }

  it("moves toasts left of the 480px drawer so they never cover its footer actions", () => {
    const unload = loadGlobals();
    try {
      const { rerender } = render(
        <ToastProvider>
          <CorrectionToast drawer={false} />
        </ToastProvider>,
      );
      const toasts = document.querySelector(".toasts") as HTMLElement;
      expect(toasts.textContent).toContain("Correction applied");
      expect(getComputedStyle(toasts).right).toBe("24px");

      rerender(
        <ToastProvider>
          <CorrectionToast drawer />
        </ToastProvider>,
      );
      expect(screen.getByRole("dialog", { name: "Invoice" })).toBeTruthy();
      expect(getComputedStyle(toasts).right).toBe("504px");
    } finally {
      unload();
    }
  });
});
