"use client";

import { useEffect, useRef, useSyncExternalStore } from "react";

/** Which billing period the dashboard shows: the customers' current period or the one right before it. */
export type PeriodKey = "current" | "previous";

let selected: PeriodKey = "current";
const listeners = new Set<() => void>();

export function setPeriod(next: PeriodKey): void {
  if (next === selected) return;
  selected = next;
  listeners.forEach((l) => l());
}

export function usePeriod(): PeriodKey {
  return useSyncExternalStore(
    (onChange) => {
      listeners.add(onChange);
      return () => listeners.delete(onChange);
    },
    () => selected,
    () => "current" as PeriodKey,
  );
}

/** The period before `[start, end)`: same length, ending where it starts (matches the backend's `previous_window`). */
export const previousPeriod = (start: number, end: number): [number, number] => [start - (end - start), start];

/** Calls `refresh` when `value` changes after the first render (the first fetch is the poll's own). */
export function useRefreshOnChange(value: unknown, refresh: () => void): void {
  const previous = useRef(value);
  useEffect(() => {
    if (previous.current === value) return;
    previous.current = value;
    refresh();
  }, [value, refresh]);
}
