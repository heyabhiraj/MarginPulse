"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { EmptyState } from "../../components/EmptyState";
import { Icon } from "../../components/Icon";
import { getMarginCustomers } from "../../lib/api";
import { CostSpreadCard } from "./_pulse/spread";
import { usePeriod, useRefreshOnChange } from "../../lib/period";
import { SampleDataButton, useDemoAvailable } from "../../components/Walkthrough";
import type { MarginList, MarginStatus } from "../../lib/types";
import { unitFromSpec } from "../../lib/units";
import { RETRY_MS, usePoll } from "../../lib/usePoll";
import { isFinanceAdmin, useCurrentUser } from "../../lib/useCurrentUser";
import { loadOnboardingState, onboards } from "./onboarding/_onboarding/steps";
import { UsageAlertBanners } from "./_pulse/alerts";
import { floorCrossings, hasCalls, statusMap } from "./_pulse/model";
import {
  CostMixPanel,
  CustomersTable,
  CustomersTableSkeleton,
  FloorAlertStrip,
  Hero,
  LatestCalls,
  PulseTiles,
} from "./_pulse/overview";

/** UX spec S1: polls every 3 s. */
const POLL_MS = 3000;

/**
 * Text for the page's single polite live region: only customers crossing the floor (into or out of
 * `below_floor`), never every poll (UX spec §8). The first response is the baseline and is not announced.
 */
function useFloorAnnouncement(data?: MarginList): string {
  const previous = useRef<Map<string, MarginStatus> | null>(null);
  const [message, setMessage] = useState("");
  useEffect(() => {
    if (!data) return;
    const lines = floorCrossings(previous.current, data.customers, data.policy.floor_bps);
    previous.current = statusMap(data.customers);
    if (lines.length) setMessage(lines.join(" "));
  }, [data]);
  return message;
}

/**
 * A self-serve company that hasn't finished onboarding steps 1–4 has no margin to show yet: send its finance admins
 * to the wizard. Deal-desk users can't connect Stripe or create plans, so they stay here (the sidebar still offers
 * Get started). Checked once per visit; seeded workspaces never go there.
 */
function useOnboardingRedirect(): void {
  const user = useCurrentUser();
  const router = useRouter();
  useEffect(() => {
    if (!user || !onboards(user) || !isFinanceAdmin(user)) return;
    let live = true;
    loadOnboardingState(user)
      .then((state) => {
        if (live && !state.complete) router.replace("/dashboard/onboarding");
      })
      .catch(() => undefined); // can't tell: stay on Margin Pulse
    return () => {
      live = false;
    };
    // Once per signed-in user: `useRouter()` may hand back a new object each render (it does in tests).
  }, [user]);
}

/** S1 — Margin Pulse, the home screen. */
export default function MarginPulsePage() {
  useOnboardingRedirect();
  const period = usePeriod();
  const demoAvailable = useDemoAvailable();
  const { data, error, loading, updatedAt, refresh } = usePoll(() => getMarginCustomers(period), POLL_MS);
  useRefreshOnChange(period, refresh); // the period menu changed: fetch that period now
  const announcement = useFloorAnnouncement(data);
  const withCalls = data ? hasCalls(data) : false;
  const view = unitFromSpec(data?.unit);
  const minutes = view.unit === "minutes";

  let body;
  if (loading) {
    body = (
      <>
        <PulseTiles loading />
        <CustomersTableSkeleton />
      </>
    );
  } else if (!data) {
    body = (
      <section className="card">
        <EmptyState icon="alert" title="Can't load margin data">
          {error?.message ? `${error.message}. ` : ""}MarginPulse tries again every {RETRY_MS / 1000} seconds.
        </EmptyState>
      </section>
    );
  } else if (!withCalls) {
    body = (
      <>
        <PulseTiles data={data} loading={false} />
        <section className="card">
          <EmptyState
            icon={minutes ? "phone" : "zap"}
            title={minutes ? "No calls yet." : "No usage yet."}
            actions={
              <>
                {demoAvailable ? <SampleDataButton /> : null}
                <Link className={demoAvailable ? "btn btn-secondary" : "btn btn-primary"} href="/dashboard/setup">
                  Open setup
                  <Icon name="arrowR" />
                </Link>
              </>
            }
          >
            {minutes
              ? "Send your first call record and MarginPulse starts tracking margin within seconds. Just looking around? Load sample data to fill this screen in one click."
              : "Send your first usage event and MarginPulse starts tracking margin within seconds."}
          </EmptyState>
        </section>
      </>
    );
  } else {
    body = (
      <>
        <UsageAlertBanners alerts={data.alerts} />
        <FloorAlertStrip customers={data.customers} floorBps={data.policy.floor_bps} />
        <PulseTiles data={data} loading={false} />
        <CustomersTable customers={data.customers} floorBps={data.policy.floor_bps} view={view} />
        <CostSpreadCard customers={data.customers} view={view} />
        <div className="pulse-lower">
          <CostMixPanel customers={data.customers} view={view} />
          <LatestCalls calls={data.latest_calls} view={view} />
        </div>
      </>
    );
  }

  return (
    <div className="pulse">
      <Hero data={data} withCalls={withCalls} loading={loading} error={error} updatedAt={updatedAt} />
      {body}
      <div id="pulse-announcer" className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>
    </div>
  );
}
