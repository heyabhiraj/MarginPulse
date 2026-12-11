"use client";

/**
 * Presenting mode (UX spec §11): larger type, secondary columns hidden, Demo button icon-only — for a 1280×800
 * projector at 125% zoom. On with `?present=1` (off with `?present=0`) or the `P` key; remembered for the browser
 * tab in sessionStorage. The flag lives on `<html data-present>` so plain CSS can react to it (globals.css).
 */
import { useEffect, useSyncExternalStore } from "react";

export const PRESENT_STORAGE_KEY = "mp-present";
const ATTRIBUTE = "data-present";

let presenting = false;
const listeners = new Set<() => void>();

function readStored(): boolean | null {
  try {
    const value = window.sessionStorage.getItem(PRESENT_STORAGE_KEY);
    return value === "1" ? true : value === "0" ? false : null;
  } catch {
    return null; // storage blocked (private mode, sandboxed frame): presenting mode still works for this page
  }
}

function store(on: boolean) {
  try {
    window.sessionStorage.setItem(PRESENT_STORAGE_KEY, on ? "1" : "0");
  } catch {
    /* see readStored */
  }
}

function apply() {
  if (typeof document === "undefined") return;
  document.documentElement.toggleAttribute(ATTRIBUTE, presenting);
}

export function isPresenting(): boolean {
  return presenting;
}

/** Turn presenting mode on or off (and remember it for this tab). */
export function setPresenting(on: boolean): void {
  presenting = on;
  apply();
  if (typeof window !== "undefined") store(on);
  listeners.forEach((listener) => listener());
}

export function togglePresenting(): void {
  setPresenting(!presenting);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Current presenting mode, re-rendering when it changes. */
export function usePresenting(): boolean {
  return useSyncExternalStore(subscribe, isPresenting, () => false);
}

/** True when a key press belongs to text entry (inputs, text areas, selects, contenteditable). */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  if (target instanceof HTMLElement && target.isContentEditable) return true;
  return Boolean(target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"], [role="textbox"]'));
}

/**
 * Wires presenting mode for the dashboard: reads `?present=1|0` (else the remembered value) on mount and toggles
 * on `P`, ignoring key presses while typing and with Ctrl/⌘/Alt held. The attribute is removed on unmount and
 * restored on the next mount.
 */
export function usePresentingShortcut(): void {
  useEffect(() => {
    const param = new URLSearchParams(window.location.search).get("present");
    const fromUrl = param === "1" || param === "true" ? true : param === "0" || param === "false" ? false : null;
    const initial = fromUrl ?? readStored() ?? presenting;
    if (initial !== presenting || fromUrl != null) setPresenting(initial);
    else apply();

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.repeat || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key !== "p" && e.key !== "P") return;
      if (isTypingTarget(e.target)) return;
      togglePresenting();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.documentElement.removeAttribute(ATTRIBUTE);
    };
  }, []);
}
