"use client";

import { useEffect, useId, useRef, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";

import { Icon } from "./Icon";

const FOCUSABLE =
  'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';

/**
 * Open modal layers, bottom to top (ruling R-45: a Dialog may open over a Drawer). Only the topmost layer handles
 * Escape and Tab, so one Escape closes one layer and the drawer's focus trap never pulls focus out of the dialog.
 */
const layerStack: object[] = [];

/**
 * Modal focus handling shared by Drawer and Dialog: focus the first control (or `[autofocus]`) on open, keep Tab
 * inside the panel, close on Escape, and on close return focus to the element that opened it — or to
 * `returnFocus()` when the opener may have been re-rendered (e.g. a polled table row).
 */
function useModalFocus(
  open: boolean,
  panel: RefObject<HTMLElement | null>,
  onClose: () => void,
  returnFocus?: () => HTMLElement | null | undefined,
) {
  const onCloseRef = useRef(onClose);
  const returnRef = useRef(returnFocus);
  useEffect(() => {
    onCloseRef.current = onClose;
    returnRef.current = returnFocus;
  });

  useEffect(() => {
    if (!open) return;
    const layer = {};
    layerStack.push(layer);
    const opener = document.activeElement as HTMLElement | null;
    const el = panel.current;
    const first = el?.querySelector<HTMLElement>("[autofocus]") ?? el?.querySelector<HTMLElement>(FOCUSABLE) ?? el;
    first?.focus();

    const onKey = (e: KeyboardEvent) => {
      const node = panel.current;
      if (!node || layerStack[layerStack.length - 1] !== layer) return; // a layer above handles it
      if (e.key === "Escape") {
        e.preventDefault();
        onCloseRef.current();
        return;
      }
      if (e.key !== "Tab") return;
      const items = Array.from(node.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (x) => !x.hasAttribute("inert") && x.getAttribute("aria-hidden") !== "true",
      );
      if (!items.length) {
        e.preventDefault();
        node.focus();
        return;
      }
      const head = items[0];
      const tail = items[items.length - 1];
      const active = document.activeElement;
      if (!node.contains(active)) {
        e.preventDefault();
        head.focus();
      } else if (e.shiftKey && (active === head || active === node)) {
        e.preventDefault();
        tail.focus();
      } else if (!e.shiftKey && active === tail) {
        e.preventDefault();
        head.focus();
      }
    };
    // Capture phase: runs before React dispatches the (portalled) keydown to ancestors such as the AppShell, so
    // its preventDefault() tells them Escape was handled here and must not also close the nav or demo panel.
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      const at = layerStack.indexOf(layer);
      if (at >= 0) layerStack.splice(at, 1);
      const target = returnRef.current?.() ?? opener;
      if (target && target.isConnected) target.focus();
    };
  }, [open, panel]);
}

type LayerProps = {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  /** Sticky actions at the bottom. */
  footer?: ReactNode;
  /** Where focus goes after closing when the opener may no longer exist. */
  returnFocus?: () => HTMLElement | null | undefined;
};

type DrawerProps = LayerProps & {
  /** Small line under the title (period, plan…). */
  subtitle?: ReactNode;
  /** Extra header content under the subtitle, e.g. a StatusPill. */
  meta?: ReactNode;
  closeLabel?: string;
};

/** Right-hand drawer, 480px; full-screen sheet below 768px (UX spec §6.2). */
export function Drawer({ open, onClose, title, subtitle, meta, children, footer, returnFocus, closeLabel = "Close" }: DrawerProps) {
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useModalFocus(open, panel, onClose, returnFocus);
  if (!open || typeof document === "undefined") return null;
  return createPortal(
    <div className="layer">
      <div className="backdrop" onClick={onClose} aria-hidden="true" />
      <div ref={panel} className="drawer" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
        <div className="drawer-head">
          <div>
            <h2 id={titleId}>{title}</h2>
            {subtitle ? <p className="small muted drawer-sub">{subtitle}</p> : null}
            {meta}
          </div>
          <button type="button" className="icon-btn sm" onClick={onClose} aria-label={closeLabel}>
            <Icon name="x" />
          </button>
        </div>
        <div className="drawer-body">{children}</div>
        {footer ? <div className="drawer-foot">{footer}</div> : null}
      </div>
    </div>,
    document.body,
  );
}

type DialogProps = LayerProps & {
  /** `alertdialog` for destructive confirmations. */
  alert?: boolean;
};

/** Centered modal dialog (override approval, release reason) with the same focus rules as the drawer. */
export function Dialog({ open, onClose, title, children, footer, returnFocus, alert = false }: DialogProps) {
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useModalFocus(open, panel, onClose, returnFocus);
  if (!open || typeof document === "undefined") return null;
  return createPortal(
    <div className="layer">
      <div className="backdrop" onClick={onClose} aria-hidden="true" />
      <div
        ref={panel}
        className="dialog"
        role={alert ? "alertdialog" : "dialog"}
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
      >
        <h2 id={titleId}>{title}</h2>
        {children}
        {footer ? <div className="dialog-actions">{footer}</div> : null}
      </div>
    </div>,
    document.body,
  );
}
