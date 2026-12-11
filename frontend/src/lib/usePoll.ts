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
 * Calls `fn` now and every `intervalMs` while mounted and `enabled`. Never overlaps requests (a `refresh()` during a
 * request re-polls as soon as it settles), pauses while the tab is hidden (`document.hidden`) and polls immediately
 * when it becomes visible again. The latest `fn` is always used, so an inline arrow function is fine.
 * A new `intervalMs` applies to the wait already scheduled. While `enabled` is false nothing is called (not even
 * `refresh()`) and `loading` stays true; turning it on polls at once.
 */
export function usePoll<T>(fn: () => Promise<T>, intervalMs = 3000, enabled = true): Poll<T> {
  const [state, setState] = useState<Omit<Poll<T>, "refresh">>({ loading: true });
  const fnRef = useRef(fn);
  const intervalRef = useRef(intervalMs);
  const enabledRef = useRef(enabled);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const waiting = useRef(false); // a next poll is scheduled on `timer`
  const lastFailed = useRef(false);
  const inFlight = useRef(false);
  const again = useRef(false);
  const alive = useRef(false);

  useEffect(() => {
    fnRef.current = fn;
    intervalRef.current = intervalMs;
    enabledRef.current = enabled;
  });

  const stop = useCallback(() => {
    clearTimeout(timer.current);
    waiting.current = false;
  }, []);

  const tick = useCallback(async (): Promise<void> => {
    if (!alive.current || !enabledRef.current || hidden()) return;
    if (inFlight.current) {
      again.current = true;
      return;
    }
    inFlight.current = true;
    stop();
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
    lastFailed.current = failed;
    if (!alive.current || !enabledRef.current) return;
    if (again.current) {
      again.current = false;
      return tick();
    }
    if (hidden()) return; // resumed by visibilitychange
    waiting.current = true;
    timer.current = setTimeout(() => {
      waiting.current = false;
      void tick();
    }, failed ? Math.max(intervalRef.current, RETRY_MS) : intervalRef.current);
  }, [stop]);

  useEffect(() => {
    alive.current = true;
    const onVisibility = () => {
      if (document.hidden) stop();
      else void tick();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      alive.current = false;
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [tick, stop]);

  // Start (or restart) when enabled; stop when disabled.
  useEffect(() => {
    enabledRef.current = enabled;
    if (enabled) void tick();
    else stop();
  }, [enabled, tick, stop]);

  // A new interval replaces the wait already scheduled (e.g. 3 s → 30 s once a check has passed).
  useEffect(() => {
    intervalRef.current = intervalMs;
    if (!waiting.current) return;
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      waiting.current = false;
      void tick();
    }, lastFailed.current ? Math.max(intervalMs, RETRY_MS) : intervalMs);
  }, [intervalMs, tick]);

  const refresh = useCallback(() => void tick(), [tick]);

  return { ...state, refresh };
}
