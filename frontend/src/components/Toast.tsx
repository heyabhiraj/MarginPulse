"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { Icon } from "./Icon";

export type ToastKind = "success" | "error" | "info";
export type ToastInput = { title: string; body?: ReactNode; kind?: ToastKind; /** ms; errors ignore it and persist. */ ttl?: number };
type ToastItem = ToastInput & { id: number; kind: ToastKind };

const MAX_TOASTS = 4;
const DEFAULT_TTL = 5000;

type ToastApi = { show(toast: ToastInput): void; dismiss(id: number): void };
const ToastContext = createContext<ToastApi | null>(null);

/** `const toast = useToast(); toast.show({ title: "Coupon applied", body: … })`. Needs a `<ToastProvider>` above. */
export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast() must be used inside <ToastProvider> (the dashboard AppShell provides one).");
  return ctx;
}

function ToastView({ toast, onDismiss }: { toast: ToastItem; onDismiss: (id: number) => void }) {
  useEffect(() => {
    if (toast.kind === "error") return; // errors persist until closed (UX spec §6.2)
    const timer = setTimeout(() => onDismiss(toast.id), toast.ttl ?? DEFAULT_TTL);
    return () => clearTimeout(timer);
  }, [toast, onDismiss]);
  const icon = toast.kind === "error" ? "alert" : toast.kind === "info" ? "info" : "checkCircle";
  return (
    <div className={`toast ${toast.kind}`}>
      <Icon name={icon} />
      <div className="t-main">
        <div className="t-title">{toast.title}</div>
        {toast.body ? <div className="t-body">{toast.body}</div> : null}
      </div>
      <button type="button" className="icon-btn sm" aria-label="Dismiss notification" onClick={() => onDismiss(toast.id)}>
        <Icon name="x" />
      </button>
    </div>
  );
}

/** Success / error / info toasts in one polite live region; success and info auto-dismiss after 5 s. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const seq = useRef(0);
  const dismiss = useCallback((id: number) => setToasts((list) => list.filter((t) => t.id !== id)), []);
  const show = useCallback((input: ToastInput) => {
    seq.current += 1;
    const item: ToastItem = { ...input, kind: input.kind ?? "success", id: seq.current };
    setToasts((list) => [...list, item].slice(-MAX_TOASTS));
  }, []);
  const api = useMemo(() => ({ show, dismiss }), [show, dismiss]);
  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <ToastView key={t.id} toast={t} onDismiss={dismiss} />
        ))}
      </div>
    </ToastContext.Provider>
  );
}
