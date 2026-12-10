"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { Icon } from "./Icon";

export type Snippet = { id: string; label: string; code: string };

/** Minimal highlighter: strings, a few keywords, `$ENV` variables — returned as React nodes (no HTML strings). */
function highlight(code: string): ReactNode[] {
  const re = /("(?:[^"\\\n]|\\.)*")|\b(import|from|const|new|await|curl)\b|(\$[A-Z_]+)/g;
  const out: ReactNode[] = [];
  let last = 0;
  let match: RegExpExecArray | null;
  while ((match = re.exec(code))) {
    if (match.index > last) out.push(code.slice(last, match.index));
    const cls = match[1] ? "tok-s" : match[2] ? "tok-k" : "tok-v";
    out.push(
      <span key={match.index} className={cls}>
        {match[0]}
      </span>,
    );
    last = re.lastIndex;
  }
  if (last < code.length) out.push(code.slice(last));
  return out;
}

/** Clipboard API first, then the legacy `execCommand("copy")`. Resolves false when neither copied the text. */
async function copyText(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      /* blocked (permissions, insecure context): try the legacy path */
    }
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  try {
    return typeof document.execCommand === "function" ? document.execCommand("copy") : false;
  } catch {
    return false;
  } finally {
    area.remove();
  }
}

/** "⌘C" on Apple keyboards (and when the platform is unknown), "Ctrl+C" elsewhere. */
function copyShortcut(): string {
  const platform = typeof navigator !== "undefined" ? navigator.platform ?? "" : "";
  return /Win|Linux|CrOS|X11/i.test(platform) ? "Ctrl+C" : "⌘C";
}

/** Select the snippet so the user can copy it by hand. */
function selectContents(node: HTMLElement | null) {
  const selection = typeof window !== "undefined" ? window.getSelection() : null;
  if (!node || !selection) return;
  const range = document.createRange();
  range.selectNodeContents(node);
  selection.removeAllRanges();
  selection.addRange(range);
}

const COPIED_MS = 2000;
/** The manual-copy hint stays up longer: the user still has to press the keys. */
const MANUAL_MS = 8000;

type CodeTabsProps = {
  snippets: Snippet[];
  /** Accessible name of the tab list. */
  label?: string;
  initial?: string;
  onCopy?(snippet: Snippet): void;
};

/**
 * Code block with language tabs and a Copy button that confirms with "Copied" (UX spec §6.2 CodeBlock).
 * Tabs follow the ARIA tabs pattern: arrows / Home / End move between tabs.
 */
export function CodeTabs({ snippets, label = "Snippet language", initial, onCopy }: CodeTabsProps) {
  const [active, setActive] = useState(initial ?? snippets[0]?.id);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "manual">("idle");
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const pre = useRef<HTMLPreElement>(null);
  const codeEl = useRef<HTMLElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const base = useId();
  const current = snippets.find((s) => s.id === active) ?? snippets[0];

  useEffect(() => () => clearTimeout(timer.current), []);
  if (!current) return null;

  const choose = (index: number) => {
    const snippet = snippets[index];
    if (!snippet) return;
    tabs.current[index]?.focus();
    setActive(snippet.id);
    clearTimeout(timer.current);
    setCopyState("idle");
  };

  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const n = snippets.length;
    let next: number | undefined;
    if (e.key === "ArrowRight") next = (index + 1) % n;
    else if (e.key === "ArrowLeft") next = (index - 1 + n) % n;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = n - 1;
    if (next === undefined) return;
    e.preventDefault();
    choose(next);
  };

  const copy = async () => {
    clearTimeout(timer.current);
    const ok = await copyText(current.code);
    if (ok) {
      setCopyState("copied");
      onCopy?.(current);
    } else {
      // Clipboard blocked: select the snippet so ⌘C / Ctrl+C copies it.
      pre.current?.focus();
      selectContents(codeEl.current);
      setCopyState("manual");
    }
    timer.current = setTimeout(() => setCopyState("idle"), ok ? COPIED_MS : MANUAL_MS);
  };
  const shortcut = copyShortcut();
  const copied = copyState === "copied";
  const manual = copyState === "manual";

  const panelId = `${base}-panel`;
  return (
    <div className="codetabs">
      <div className="code-bar">
        <div className="seg" role="tablist" aria-label={label}>
          {snippets.map((s, index) => (
            <button
              key={s.id}
              ref={(el) => {
                tabs.current[index] = el;
              }}
              type="button"
              role="tab"
              id={`${base}-tab-${s.id}`}
              aria-selected={s.id === current.id}
              aria-controls={panelId}
              tabIndex={s.id === current.id ? 0 : -1}
              onClick={() => choose(index)}
              onKeyDown={(e) => onKeyDown(e, index)}
            >
              {s.label}
            </button>
          ))}
        </div>
        <button
          type="button"
          className={`btn btn-secondary btn-sm copy-btn${copied ? " copied" : ""}${manual ? " manual" : ""}`}
          onClick={copy}
        >
          <Icon name={copied ? "check" : "copy"} />
          {copied ? "Copied" : manual ? `Press ${shortcut} to copy` : "Copy"}
        </button>
      </div>
      <div className="code" role="tabpanel" id={panelId} aria-labelledby={`${base}-tab-${current.id}`}>
        <pre tabIndex={0} ref={pre}>
          <code ref={codeEl}>{highlight(current.code)}</code>
        </pre>
      </div>
      <span className="sr-only" role="status">
        {copied
          ? `${current.label} snippet copied to clipboard`
          : manual
            ? `Couldn't copy automatically. The ${current.label} snippet is selected; press ${shortcut} to copy it.`
            : ""}
      </span>
    </div>
  );
}
