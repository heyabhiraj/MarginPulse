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

async function copyText(text: string): Promise<void> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      /* fall back below (e.g. insecure context) */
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
    document.execCommand("copy");
  } finally {
    area.remove();
  }
}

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
  const [copied, setCopied] = useState(false);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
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
    setCopied(false);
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
    await copyText(current.code);
    setCopied(true);
    onCopy?.(current);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 2000);
  };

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
        <button type="button" className={`btn btn-secondary btn-sm copy-btn${copied ? " copied" : ""}`} onClick={copy}>
          <Icon name={copied ? "check" : "copy"} />
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <div className="code" role="tabpanel" id={panelId} aria-labelledby={`${base}-tab-${current.id}`}>
        <pre tabIndex={0}>
          <code>{highlight(current.code)}</code>
        </pre>
      </div>
      <span className="sr-only" role="status">
        {copied ? `${current.label} snippet copied to clipboard` : ""}
      </span>
    </div>
  );
}
