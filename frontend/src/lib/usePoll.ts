"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, toApiError } from "./api";

/** After a failed poll, wait this long before retrying (UX spec S1: "Paused — retrying in 5s"). */
export const RETRY_MS = 5000;

export type Poll<T> = {
  /** Last successful result; kept while a later poll fails so screens can show stale data with a paused badge. */
  data?: T;
  /** Error from the most recent poll; cleared by the next success. */
  error?: ApiError;
  /** True until the first poll settles (success or error) — drives skeletons. */
  loading: boolean;
  /** `Date.now()` of the last success. */
  updatedAt?: number;
  /** Poll now (e.g. after an action) and restart the interval. */
  refresh(): void;
};

const hidden = () => typeof document !== "undefined" && document.hidden;

/**
 * Calls `fn` now and every `intervalMs` while mounted. Never overlaps requests (a `refresh()` during a request
 * re-polls as soon as it settles), pauses while the tab is hidden (`document.hidden`) and polls immediately when
 * it becomes visible again. The latest `fn` is always used, so an inline arrow function is fine.
 */
export function usePoll<T>(fn: () => Promise<T>, intervalMs = 3000): Poll<T> {
  const [state, setState] = useState<Omit<Poll<T>, "refresh">>({ loading: true });
  const fnRef = useRef(fn);
  const intervalRef = useRef(intervalMs);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const inFlight = useRef(false);
  const again = useRef(false);
  const alive = useRef(false);

  useEffect(() => {
    fnRef.current = fn;
    intervalRef.current = intervalMs;
  });

  const tick = useCallback(async (): Promise<void> => {
    if (!alive.current || hidden()) return;
    if (inFlight.current) {
      again.current = true;
      return;
    }
    inFlight.current = true;
    clearTimeout(timer.current);
    let failed = false;
    try {
      const data = await fnRef.current();
      if (alive.current) setState({ data, error: undefined, loading: false, updatedAt: Date.now() });
    } catch (error) {
      failed = true;
      if (alive.current) setState((prev) => ({ ...prev, error: toApiError(error), loading: false }));
    } finally {
      inFlight.current = false;
    }
    if (!alive.current) return;
    if (again.current) {
      again.current = false;
      return tick();
    }
    if (hidden()) return; // resumed by visibilitychange
    timer.current = setTimeout(() => void tick(), failed ? Math.max(intervalRef.current, RETRY_MS) : intervalRef.current);
  }, []);

  useEffect(() => {
    alive.current = true;
    void tick();
    const onVisibility = () => {
      if (document.hidden) clearTimeout(timer.current);
      else void tick();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      alive.current = false;
      clearTimeout(timer.current);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [tick]);

  const refresh = useCallback(() => void tick(), [tick]);

  return { ...state, refresh };
}
