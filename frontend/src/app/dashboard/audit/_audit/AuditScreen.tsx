"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { LiveIndicator } from "../../../../components/AppShell";
import { EmptyState } from "../../../../components/EmptyState";
import { Icon, type IconName } from "../../../../components/Icon";
import { getPlans, listAudit, toApiError, verifyAudit } from "../../../../lib/api";
import { clock, timeTitle } from "../../../../lib/format";
import type { AuditEvent, AuditKind, AuditVerify } from "../../../../lib/types";
import { MINUTES_VIEW, unitOf, unitView, type UnitView } from "../../../../lib/units";
import { usePoll } from "../../../../lib/usePoll";
import { useCurrentUser } from "../../../../lib/useCurrentUser";
import {
  actorKindOf,
  actorLong,
  categoryOf,
  chainBadge,
  describeEvent,
  detailRows,
  filtersFor,
  groupByDay,
  matches,
  type ChainBadge,
} from "./model";
import "./audit.css";

const POLL_MS = 5000;
const LIMIT = 200;
const SEARCH_DEBOUNCE_MS = 150;

type Filter = AuditKind | "all";
type Chain =
  | { state: "checking" }
  | { state: "done"; badge: ChainBadge; checkedAt: number }
  | { state: "error"; message: string };

const ACTOR_ICON: Record<string, IconName> = { agent: "robot", user: "user", api: "plug" };

/** Verify both hash chains on load and on "Verify now"; only the explicit check is announced. */
function useChain(announce: (text: string) => void, view: UnitView) {
  const [chain, setChain] = useState<Chain>({ state: "checking" });
  const seq = useRef(0);
  const verify = useCallback(
    async (spoken: boolean) => {
      const mine = ++seq.current;
      setChain({ state: "checking" });
      try {
        const report: AuditVerify = await verifyAudit();
        if (mine !== seq.current) return;
        const badge = chainBadge(report, view);
        setChain({ state: "done", badge, checkedAt: Date.now() });
        if (spoken) announce(badge.state === "verified" ? `${badge.text}.` : `${badge.text}. ${badge.reason}.`);
      } catch (e) {
        if (mine !== seq.current) return;
        setChain({ state: "error", message: toApiError(e).message });
        if (spoken) announce("Couldn't check the chain.");
      }
    },
    [announce, view],
  );
  useEffect(() => {
    void verify(false);
  }, [verify]);
  return { chain, verify };
}

export function AuditScreen() {
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const [raw, setRaw] = useState<Record<number, boolean>>({});
  const [announcement, setAnnouncement] = useState("");
  // A self-serve company's unit comes from /plans (fresh); `/auth/me` may predate its first plan. Aurva: minutes.
  const user = useCurrentUser();
  const plans = usePoll(getPlans, 60_000, user?.tenant?.source === "self_serve");
  const view = plans.data ? unitView(plans.data.unit, plans.data.unit_label) : unitOf(user);
  const { chain, verify } = useChain(setAnnouncement, view);

  const poll = usePoll(
    () => listAudit({ kind: filter === "all" ? undefined : filter, limit: LIMIT }).then((r) => ({ filter, items: r.items })),
    POLL_MS,
  );
  const { refresh } = poll;
  const firstFilter = useRef(true);
  useEffect(() => {
    if (firstFilter.current) {
      firstFilter.current = false;
      return;
    }
    refresh(); // the poll function now asks for the new kind
  }, [filter, refresh]);

  useEffect(() => {
    const timer = setTimeout(() => setSearch(query), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [query]);

  const items = poll.data?.filter === filter ? poll.data.items : undefined;
  const shown = useMemo(() => (items ?? []).filter((e) => matches(e, search, view)), [items, search, view]);
  const groups = useMemo(() => groupByDay(shown, new Date()), [shown]);
  const brokenRecord = chain.state === "done" && chain.badge.state === "broken" ? chain.badge.auditRecord : null;
  const gapLoaded = brokenRecord != null && shown.some((e) => e.id === brokenRecord);

  const showGap = () => {
    const gap = document.getElementById("audit-gap");
    if (!gap) return;
    gap.scrollIntoView?.({ block: "center" });
    gap.focus();
  };
  const clearFilters = () => {
    setFilter("all");
    setQuery("");
    setSearch("");
  };

  let list;
  if (!items && !poll.error) {
    list = (
      <div className="card-body" aria-busy="true">
        <span className="sr-only">Loading events…</span>
        <ul className="tl" aria-hidden="true">
          {[0, 1, 2, 3].map((i) => (
            <li className="ev" key={i}>
              <span className="sk" style={{ width: 40, height: 12 }} />
              <span className="sk" style={{ width: 32, height: 32, borderRadius: 10 }} />
              <span className="sk" style={{ width: "70%", height: 14 }} />
            </li>
          ))}
        </ul>
      </div>
    );
  } else if (!items) {
    list = (
      <EmptyState
        tone="error"
        title="Couldn't load the audit trail"
        actions={
          <button type="button" className="btn btn-secondary" onClick={refresh}>
            <Icon name="refresh" />
            Try again
          </button>
        }
      >
        {poll.error?.message ?? "MarginPulse didn't answer."} Retrying every 5 seconds.
      </EmptyState>
    );
  } else if (!shown.length) {
    list =
      filter === "all" && !search.trim() ? (
        <EmptyState icon="shield" title="No events yet">
          Decisions, invoice checks, call batches and setting changes are recorded here as they happen.
        </EmptyState>
      ) : (
        <EmptyState
          icon="search"
          title="No matching events"
          actions={
            <button type="button" className="btn btn-secondary" onClick={clearFilters}>
              Clear filters
            </button>
          }
        >
          Try another filter or clear the search.
        </EmptyState>
      );
  } else {
    list = groups.map((g) => (
      <div key={g.label}>
        <h3 className="tl-day">
          <Icon name="calendar" />
          {g.label}
        </h3>
        <ul className="tl">
          {g.items.map((e) => (
            <EventRow
              view={view}
              key={e.id}
              e={e}
              open={!!open[e.id]}
              raw={!!raw[e.id]}
              gap={e.id === brokenRecord}
              onToggle={() => setOpen((o) => ({ ...o, [e.id]: !o[e.id] }))}
              onRaw={() => setRaw((r) => ({ ...r, [e.id]: !r[e.id] }))}
            />
          ))}
        </ul>
      </div>
    ));
  }

  return (
    <div className="audit">
      <div className="page-head">
        <div>
          <h1>Audit trail</h1>
          <p>
            Every decision, invoice check and setting change, in order. Each record carries the hash of the one before it,
            so gaps show up.
          </p>
        </div>
        <div className="actions">
          <ChainStatus chain={chain} gapLoaded={gapLoaded} onShowGap={showGap} onVerify={() => void verify(true)} />
        </div>
      </div>
      <div id="audit-announcer" className="sr-only" aria-live="polite">
        {announcement}
      </div>
      <div className="audit-tools">
        <div className="chips" role="group" aria-label="Filter events">
          {filtersFor(view).map((f) => (
            <button
              key={f.key}
              type="button"
              className="fchip"
              aria-pressed={filter === f.key}
              onClick={() => setFilter(f.key)}
            >
              {f.label}
            </button>
          ))}
        </div>
        <div className="audit-search">
          {poll.error && items ? <LiveIndicator updatedAt={poll.updatedAt} error={poll.error} /> : null}
          <div className="control has-icon search">
            <span className="lead">
              <Icon name="search" />
            </span>
            <input
              className="input"
              type="search"
              placeholder="Search events"
              aria-label="Search events"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
        </div>
      </div>
      <section className="card" aria-label="Events" aria-busy={!items && !poll.error ? true : undefined}>
        {list}
      </section>
    </div>
  );
}

function ChainStatus({
  chain,
  gapLoaded,
  onShowGap,
  onVerify,
}: {
  chain: Chain;
  gapLoaded: boolean;
  onShowGap(): void;
  onVerify(): void;
}) {
  let badge;
  let note = null;
  if (chain.state === "checking") {
    badge = (
      <span className="pill neutral lg">
        <Icon name="spinner" spin />
        <span>Checking…</span>
      </span>
    );
  } else if (chain.state === "error") {
    badge = (
      <span className="pill neutral lg" title={chain.message}>
        <Icon name="alert" />
        <span>Couldn&apos;t check the chain</span>
      </span>
    );
  } else if (chain.badge.state === "verified") {
    badge = (
      <>
        <span className="pill good lg">
          <Icon name="shield" />
          <span>{chain.badge.text}</span>
        </span>
        <span className="small muted" title={timeTitle(new Date(chain.checkedAt))}>
          checked {clock(new Date(chain.checkedAt))}
        </span>
      </>
    );
  } else {
    badge = (
      <span className="pill crit lg" title={chain.badge.reason}>
        <Icon name="alert" />
        <span>{chain.badge.text}</span>
      </span>
    );
    note = (
      <p className="chain-note">
        <span className="chain-reason">{chain.badge.reason}</span>
        {gapLoaded ? (
          <button type="button" className="link-btn" onClick={onShowGap}>
            Show where
          </button>
        ) : null}
      </p>
    );
  }
  return (
    <div className="chain" role="group" aria-label="Audit chain status">
      <div className="chain-row">
        {badge}
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          aria-disabled={chain.state === "checking" || undefined}
          onClick={() => {
            if (chain.state !== "checking") onVerify();
          }}
        >
          <Icon name="refresh" />
          Verify now
        </button>
      </div>
      {note}
    </div>
  );
}

type EventRowProps = {
  e: AuditEvent;
  view?: UnitView;
  open: boolean;
  raw: boolean;
  /** This record is where the audit chain breaks (R-9). */
  gap: boolean;
  onToggle(): void;
  onRaw(): void;
};

function EventRow({ e, view = MINUTES_VIEW, open, raw, gap, onToggle, onRaw }: EventRowProps) {
  const detailsId = `evd-${e.id}`;
  const category = categoryOf(e.action, view);
  const kind = actorKindOf(e);
  return (
    <>
      {gap ? (
        <li className="gap-row" id="audit-gap" tabIndex={-1}>
          <Icon name="alert" />
          {`Record #${e.id} doesn't match the chain: it, or its link to the record before it, changed after it was written.`}
        </li>
      ) : null}
      <li className="ev">
        <time dateTime={e.created_at} title={timeTitle(e.created_at)}>
          {clock(e.created_at)}
        </time>
        <span className={`ev-ic ${kind}`} aria-hidden="true">
          <Icon name={ACTOR_ICON[kind] ?? "cog"} />
        </span>
        <div>
          <p className="ev-text">{describeEvent(e, view)}</p>
          <p className="ev-meta">
            {actorLong(e)} · {category}
          </p>
        </div>
        <button type="button" className="ev-toggle" aria-expanded={open} aria-controls={detailsId} onClick={onToggle}>
          <Icon name="chevR" />
          Details<span className="sr-only"> for record #{e.id}</span>
        </button>
        {open ? (
          <div className="ev-details" id={detailsId}>
            <dl>
              <dt>Record</dt>
              <dd>#{e.id}</dd>
              <dt>Category</dt>
              <dd>{category}</dd>
              <dt>Action</dt>
              <dd>
                <code>{e.action}</code>
              </dd>
              <dt>Actor</dt>
              <dd>{actorLong(e)}</dd>
              <dt>Time</dt>
              <dd>{timeTitle(e.created_at)}</dd>
              <dt>Subject</dt>
              <dd>
                {e.subject_type} <code>{e.subject_id}</code>
              </dd>
              {detailRows(e.details).map(([label, value]) => (
                <DetailPair key={label} label={label} value={value} />
              ))}
            </dl>
            <button type="button" className="link-btn small ev-raw" aria-expanded={raw} onClick={onRaw}>
              {raw ? "Hide raw" : "View raw"}
            </button>
            {raw ? (
              <pre tabIndex={0} aria-label={`Raw record ${e.id}`}>
                {JSON.stringify(e, null, 2)}
              </pre>
            ) : null}
          </div>
        ) : null}
      </li>
    </>
  );
}

function DetailPair({ label, value }: { label: string; value: string }) {
  return (
    <>
      <dt>{label.charAt(0).toUpperCase() + label.slice(1)}</dt>
      <dd>{value}</dd>
    </>
  );
}
