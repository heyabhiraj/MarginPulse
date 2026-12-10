"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from "react";

import { LiveIndicator, useShellUser } from "../../../../components/AppShell";
import { EmptyState } from "../../../../components/EmptyState";
import { Icon } from "../../../../components/Icon";
import { StatusPill, statusLabel } from "../../../../components/StatusPill";
import { listInvoices, me } from "../../../../lib/api";
import { int, pct, signedInt, usd } from "../../../../lib/format";
import type { Invoice, Me } from "../../../../lib/types";
import { usePoll } from "../../../../lib/usePoll";
import { InvoiceDrawer, InvoiceStatus } from "./InvoiceDrawer";
import { STATUS_HELP, customerOf, holdBanner, minuteGap, periodOf, shortId, statusChanges } from "./model";
import "./invoices.css";

/** UX spec S4: the list polls every 5 s so a held invoice turning Paid shows up without a reload. */
const POLL_MS = 5000;

/** The signed-in user: the shell's identity, or `/auth/me` when the page renders on its own. */
function useCurrentUser(): Me | null {
  const shellUser = useShellUser();
  const [own, setOwn] = useState<Me | null>(null);
  useEffect(() => {
    if (shellUser) return;
    let live = true;
    me()
      .then((user) => {
        if (live) setOwn(user);
      })
      .catch(() => undefined); // gating fails safe: no user → not a finance admin → actions disabled
    return () => {
      live = false;
    };
  }, [shellUser]);
  return shellUser ?? own;
}

const newer = (a: Invoice, b: Invoice) => Date.parse(a.updated_at) > Date.parse(b.updated_at);

export function InvoicesScreen() {
  const user = useCurrentUser();
  const poll = usePoll(listInvoices, POLL_MS);
  const { refresh } = poll;
  const [patches, setPatches] = useState<Record<string, Invoice>>({});
  const [openId, setOpenId] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  // Focus return (UX §6.2 Drawer): the invoking row's button is looked up when the drawer closes, so it is found
  // even if polls re-rendered the table meanwhile.
  const opener = useRef<{ id: string; via: "row" | "banner" } | null>(null);
  const rowButtons = useRef(new Map<string, HTMLButtonElement>());
  const reviewButton = useRef<HTMLButtonElement>(null);

  // An action's response wins until the poll has caught up with it.
  const items = useMemo(
    () =>
      (poll.data?.items ?? []).map((inv) => {
        const patch = patches[inv.stripe_invoice_id];
        return patch && newer(patch, inv) ? patch : inv;
      }),
    [poll.data, patches],
  );
  const held = items.filter((i) => i.status === "held");
  const shadowMisses = items.filter((i) => i.status === "shadow_mismatch");
  const open = openId ? items.find((i) => i.stripe_invoice_id === openId) ?? null : null;
  // The open invoice left the list (e.g. deleted at Stripe): forget it rather than reopen it on a later poll.
  useEffect(() => {
    if (openId && poll.data && !open) setOpenId(null);
  }, [openId, poll.data, open]);

  // One polite announcement per meaningful change: an invoice changing status (never the first load).
  const seen = useRef<Map<string, Invoice["status"]> | null>(null);
  useEffect(() => {
    if (!poll.data) return;
    const next = new Map(items.map((i) => [i.stripe_invoice_id, i.status] as const));
    if (seen.current) {
      const lines = statusChanges(seen.current, items, statusLabel);
      if (lines.length) setAnnouncement(lines.join(" "));
    }
    seen.current = next;
  }, [items, poll.data]);

  const openInvoice = (id: string, via: "row" | "banner") => {
    opener.current = { id, via };
    setOpenId(id);
  };
  const close = useCallback(() => setOpenId(null), []);
  const returnFocus = useCallback(() => {
    const from = opener.current;
    if (!from) return null;
    if (from.via === "banner" && reviewButton.current?.isConnected) return reviewButton.current;
    return rowButtons.current.get(from.id) ?? null;
  }, []);
  const onUpdated = useCallback(
    (inv: Invoice) => {
      setPatches((p) => ({ ...p, [inv.stripe_invoice_id]: inv }));
      refresh();
    },
    [refresh],
  );

  const onRowClick = (id: string) => (e: MouseEvent<HTMLTableRowElement>) => {
    if ((e.target as HTMLElement).closest("a,button,[tabindex]")) return;
    if (typeof window !== "undefined" && window.getSelection?.()?.toString()) return;
    openInvoice(id, "row");
  };

  const periods = new Set(items.map(periodOf).filter(Boolean));
  const title = periods.size === 1 ? `Invoices · ${[...periods][0]}` : "Invoices";

  let content;
  if (poll.loading) {
    content = <InvoicesSkeleton />;
  } else if (!poll.data) {
    content = (
      <section className="card">
        <EmptyState
          tone="error"
          title="Couldn't load invoices"
          actions={
            <button type="button" className="btn btn-secondary" onClick={refresh}>
              <Icon name="refresh" />
              Try again
            </button>
          }
        >
          {poll.error?.message ?? "MarginPulse didn't answer."} Retrying every 5 seconds.
        </EmptyState>
      </section>
    );
  } else if (!items.length) {
    content = (
      <section className="card">
        <EmptyState
          icon="receipt"
          title="Nothing to verify yet"
          actions={
            <Link className="btn btn-secondary" href="/dashboard">
              Open Margin Pulse
            </Link>
          }
        >
          No invoices yet. They appear when a billing period closes.
        </EmptyState>
      </section>
    );
  } else {
    content = (
      <section className="card" aria-labelledby="inv-title">
        <div className="card-head">
          <div>
            <h2 id="inv-title">{title}</h2>
            <p>Minutes are Stripe / call ledger. Click a row for the verification detail.</p>
          </div>
        </div>
        <div className="table-wrap">
          <table className="dt cards inv-table">
            <caption className="sr-only">Invoices with their verification status</caption>
            <thead>
              <tr>
                <th scope="col">Invoice</th>
                <th scope="col">Customer</th>
                <th scope="col" className="col-sec">
                  Period
                </th>
                <th scope="col">Minutes (Stripe / Ledger)</th>
                <th scope="col" className="r">
                  Amount
                </th>
                <th scope="col">Status</th>
                <th scope="col" className="r">
                  Margin
                </th>
                <th scope="col">
                  <span className="sr-only">Open</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((inv) => {
                const id = inv.stripe_invoice_id;
                const period = inv.status === "not_checked" ? "First invoice · no usage" : periodOf(inv) ?? "—";
                const gap = minuteGap(inv);
                const known = inv.stripe_quantity != null || inv.ledger_quantity != null;
                const idCell = `inv-id-${id}`;
                return (
                  <tr key={id} data-row-act="1" onClick={onRowClick(id)}>
                    <td className="c-hide" id={idCell}>
                      <code title={id}>{shortId(id)}</code>
                    </td>
                    <th scope="row" className="c-name">
                      {customerOf(inv)}
                      <span className="inv-id only-cards">{period}</span>
                    </th>
                    <td className="c-hide col-sec">{period}</td>
                    <td className="c-hide">
                      {known ? (
                        <span className="min-pair">
                          {inv.stripe_quantity != null ? int(inv.stripe_quantity) : "—"} /{" "}
                          {inv.ledger_quantity != null ? int(inv.ledger_quantity) : "—"}
                          {gap && !inv.correction_cents ? (
                            <span className="diff">
                              <Icon name="alert" />
                              <span className="sr-only">differs by </span>
                              {signedInt(gap)}
                            </span>
                          ) : null}
                        </span>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td className="r num c-margin">{inv.invoice_total_cents != null ? usd(inv.invoice_total_cents) : "—"}</td>
                    <td className="c-status">
                      <InvoiceStatus inv={inv} />
                    </td>
                    <td className="r num c-hide">{pct(inv.realized_margin_bps)}</td>
                    <td className="r c-go">
                      <button
                        type="button"
                        className="icon-btn sm"
                        aria-label={`Open verification for ${customerOf(inv)}`}
                        aria-describedby={idCell}
                        ref={(el) => {
                          if (el) rowButtons.current.set(id, el);
                          else rowButtons.current.delete(id);
                        }}
                        onClick={() => openInvoice(id, "row")}
                      >
                        <Icon name="chevR" />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    );
  }

  const banner = holdBanner(held.length);
  return (
    <div className="inv">
      <div className="page-head">
        <div>
          <h1>Invoices</h1>
          <p>Every usage invoice is verified against your call ledger before it charges. Held invoices explain themselves.</p>
        </div>
        {poll.error && poll.data ? (
          <div className="actions">
            <LiveIndicator updatedAt={poll.updatedAt} error={poll.error} />
          </div>
        ) : null}
      </div>
      <div id="inv-announcer" className="sr-only" aria-live="polite">
        {announcement}
      </div>
      {held.length ? (
        <div className="strip crit" role="group" aria-label="Held invoices">
          <Icon name="pause" />
          <p>
            <strong>{banner.lead}</strong>
            {banner.rest}
          </p>
          <button
            ref={reviewButton}
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => openInvoice(held[0].stripe_invoice_id, "banner")}
          >
            Review<span className="sr-only"> {customerOf(held[0])}</span>
            <Icon name="arrowR" />
          </button>
        </div>
      ) : shadowMisses.length ? (
        <div className="strip warn">
          <Icon name="eye" />
          <p>
            <strong>Shadow mode:</strong> {shadowMisses.length} {shadowMisses.length === 1 ? "invoice" : "invoices"} didn&apos;t
            match the call ledger and charged anyway. Switch to Enforce in Setup to hold them.
          </p>
          <Link className="btn btn-ghost btn-sm" href="/dashboard/setup">
            Open Setup
          </Link>
        </div>
      ) : null}
      {content}
      <details className="card">
        <summary>
          <h2>What each status means</h2>
          <Icon name="chevD" />
        </summary>
        <ul className="legend-grid">
          {STATUS_HELP.map(([status, text]) => (
            <li key={status}>
              <StatusPill status={status} />
              <span>{text}</span>
            </li>
          ))}
        </ul>
      </details>
      {open ? (
        <InvoiceDrawer
          key={open.stripe_invoice_id}
          inv={open}
          user={user}
          onClose={close}
          returnFocus={returnFocus}
          onUpdated={onUpdated}
          announce={setAnnouncement}
        />
      ) : null}
    </div>
  );
}

function InvoicesSkeleton() {
  return (
    <section className="card" aria-busy="true" aria-labelledby="inv-title">
      <div className="card-head">
        <h2 id="inv-title">Invoices</h2>
      </div>
      <span className="sr-only">Loading invoices…</span>
      <div className="table-wrap" aria-hidden="true">
        <table className="dt">
          <tbody>
            {[0, 1, 2].map((i) => (
              <tr className="sk-row" key={i}>
                <td><span className="sk" style={{ width: 90, height: 14 }} /></td>
                <td><span className="sk" style={{ width: 150, height: 14 }} /></td>
                <td><span className="sk" style={{ width: 120, height: 14 }} /></td>
                <td><span className="sk" style={{ width: 80, height: 22, borderRadius: 999 }} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
