"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";

import { DemoConsole } from "./DemoConsole";
import { Icon, type IconName } from "./Icon";
import { Brand } from "./Logomark";
import { ToastProvider, useToast } from "./Toast";
import { TOUR_KEY, Walkthrough } from "./Walkthrough";
import { onboards, loadOnboardingState } from "../app/dashboard/onboarding/_onboarding/steps";
import { demoProgress, getMarginCustomers, listInvoices } from "../lib/api";
import { periodLabel } from "../lib/format";
import { previousPeriod, setPeriod, usePeriod, useRefreshOnChange } from "../lib/period";
import { usePresentingShortcut } from "../lib/present";
import type { EnforcementMode, Me, Role } from "../lib/types";
import { RETRY_MS, usePoll } from "../lib/usePoll";

// --- navigation -----------------------------------------------------------------------------------------

type NavItem = { id: string; label: string; href: string; icon: IconName };

/** Sidebar order = demo order (UX spec §3). */
export const NAV_GROUPS: { label: string; items: NavItem[] }[] = [
  {
    label: "Margin Guard",
    items: [
      { id: "pulse", label: "Margin Pulse", href: "/dashboard", icon: "pulse" },
      { id: "deals", label: "Deal Desk", href: "/dashboard/deals", icon: "handshake" },
      { id: "invoices", label: "Invoices", href: "/dashboard/invoices", icon: "receipt" },
      { id: "audit", label: "Audit", href: "/dashboard/audit", icon: "shield" },
    ],
  },
  {
    label: "Workspace",
    items: [
      { id: "setup", label: "Settings", href: "/dashboard/setup", icon: "cog" },
    ],
  },
];
/** Reachable from the Settings tabs (not the sidebar): they keep their own breadcrumb and highlight Settings. */
const SETTINGS_TAB_ITEMS: NavItem[] = [
  { id: "plans", label: "Plans", href: "/dashboard/plans", icon: "layers" },
  { id: "costs", label: "Costs", href: "/dashboard/costs", icon: "table" },
  { id: "import", label: "CSV check", href: "/dashboard/import", icon: "table" },
];
/** Shown at the top of Workspace while a self-serve company hasn't finished onboarding steps 1–4. */
export const ONBOARDING_ITEM: NavItem = { id: "onboarding", label: "Get started", href: "/dashboard/onboarding", icon: "zap" };
// The onboarding page keeps its breadcrumb and title after the item leaves the nav (it stays reachable from Setup).
const NAV_ITEMS = [ONBOARDING_ITEM, ...NAV_GROUPS.flatMap((g) => g.items), ...SETTINGS_TAB_ITEMS];

function navGroups(getStarted: boolean): { label: string; items: NavItem[] }[] {
  if (!getStarted) return NAV_GROUPS;
  return NAV_GROUPS.map((g) => (g.label === "Workspace" ? { ...g, items: [ONBOARDING_ITEM, ...g.items] } : g));
}

function activeItem(pathname: string): NavItem {
  const exact = NAV_ITEMS.find((item) => item.href !== "/dashboard" && (pathname === item.href || pathname.startsWith(`${item.href}/`)));
  return exact ?? NAV_GROUPS[0].items[0]; // /dashboard and /dashboard/customers/* belong to Margin Pulse
}

export const ROLE_LABELS: Record<Role, string> = { finance_admin: "Finance admin", deal_desk: "Deal desk" };
const roleLabel = (role?: string | null) => (role ? (ROLE_LABELS as Record<string, string>)[role] ?? role : null);

/** A self-serve company's invoices are checked against its usage ledger; Aurva's against its call ledger. */
const modeTip = (mode: EnforcementMode, selfServe: boolean) =>
  mode === "shadow"
    ? "Shadow mode: MarginPulse records what it would block or hold, but doesn't stop anything."
    : `Enforcing: blocks discounts below the floor and holds invoices that don't match the ${selfServe ? "usage" : "call"} ledger.`;

const humanize = (id: string) => id.replace(/[-_]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());

// --- shell context: signed-in user + page breadcrumb ------------------------------------------------------

type ShellContextValue = { user: Me; setCrumb(label: string | null): void };
const ShellContext = createContext<ShellContextValue | null>(null);

/** The signed-in identity, or null outside the dashboard shell (e.g. a page rendered alone in a test). */
export function useShellUser(): Me | null {
  return useContext(ShellContext)?.user ?? null;
}

/** Let a page name the last breadcrumb, e.g. the customer on `/dashboard/customers/[id]`. No-op outside the shell. */
export function useCrumb(label: string | null | undefined): void {
  const ctx = useContext(ShellContext);
  const setCrumb = ctx?.setCrumb;
  useEffect(() => {
    if (!setCrumb) return;
    setCrumb(label ?? null);
    return () => setCrumb(null);
  }, [setCrumb, label]);
}

// --- live indicator ---------------------------------------------------------------------------------------

/**
 * "Connected" / "Paused — retrying in 5s" (UX spec S1). Deliberately not a
 * live region: only meaningful changes are announced, never every poll (UX spec §8).
 */
export function LiveIndicator({ updatedAt, error, className }: { updatedAt?: number; error?: unknown; className?: string }) {
  const paused = Boolean(error);
  const text = paused
    ? `Paused — retrying in ${RETRY_MS / 1000}s`
    : updatedAt
      ? "Connected"
      : "Connecting…";
  return (
    <span className={`live${paused ? " paused" : ""}${className ? ` ${className}` : ""}`}>
      <span className="live-dot" aria-hidden="true" />
      <span className="live-text">{text}</span>
    </span>
  );
}

// --- Checkout return ---------------------------------------------------------------------------------------

/**
 * Stripe Checkout sends the buyer back to `/dashboard?checkout=success` or `/dashboard/setup?checkout=cancelled`
 * (backend routers/setup.py). Say what happened once, then drop the param so a reload doesn't say it again.
 */
function CheckoutReturn() {
  const toast = useToast();
  useEffect(() => {
    const url = new URL(window.location.href);
    const outcome = url.searchParams.get("checkout");
    if (outcome !== "success" && outcome !== "cancelled") return;
    if (outcome === "success") {
      toast.show({ title: "Customer onboarded", body: "They'll appear on Margin Pulse once Stripe confirms." });
    } else {
      toast.show({ kind: "info", title: "Checkout cancelled", body: "No customer was added." });
    }
    url.searchParams.delete("checkout");
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  }, [toast]);
  return null;
}

// --- shell -----------------------------------------------------------------------------------------------

type AppShellProps = {
  user: Me;
  onSignOut(): void;
  /** Called when a background poll gets 401 (session expired or revoked). */
  onSessionExpired?(): void;
  /** Demo console body; defaults to the S7 `DemoConsole` (dev builds, finance admins only). */
  demoConsole?: ReactNode;
  children: ReactNode;
};

const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]),[tabindex]:not([tabindex="-1"])';

/** Below this width the sidebar is an off-canvas overlay (UX spec §9; matches the 1023px media query in globals.css). */
const NARROW_QUERY = "(max-width: 1023px)";
/** Below this width the 380px demo console overlays the page instead of pushing it aside (the 1280px rule in globals.css). */
const DEMO_OVERLAY_QUERY = "(max-width: 1279px)";

const matchesNow = (query: string) =>
  typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches;

function subscribeNarrow(onChange: () => void): () => void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => undefined;
  const mql = window.matchMedia(NARROW_QUERY);
  if (typeof mql.addEventListener === "function") {
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }
  mql.addListener?.(onChange); // Safari < 14
  return () => mql.removeListener?.(onChange);
}
const narrowNow = () => matchesNow(NARROW_QUERY);

/** True while the viewport is below 1024px, i.e. the sidebar is off-canvas. */
function useNarrowViewport(): boolean {
  return useSyncExternalStore(subscribeNarrow, narrowNow, () => false);
}
// Shell badges refresh a little slower than page data; pages poll their own data every 3 s.
const SHELL_POLL_MS = 5000;

export function AppShell({ user, onSignOut, onSessionExpired, demoConsole, children }: AppShellProps) {
  const pathname = usePathname() ?? "/dashboard";
  const current = activeItem(pathname);
  const [crumb, setCrumb] = useState<string | null>(null);
  const [navOpen, setNavOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [demoOpen, setDemoOpen] = useState(false);
  const [demoAvailable, setDemoAvailable] = useState(false);
  const sidebarRef = useRef<HTMLElement>(null);
  const menuBtnRef = useRef<HTMLButtonElement>(null);
  const profileRef = useRef<HTMLDivElement>(null);
  const profileBtnRef = useRef<HTMLButtonElement>(null);
  const demoBtnRef = useRef<HTMLButtonElement>(null);
  const demoRef = useRef<HTMLElement>(null);

  const period = usePeriod();
  const margin = usePoll(() => getMarginCustomers(period), SHELL_POLL_MS);
  useRefreshOnChange(period, margin.refresh);
  const [periodOpen, setPeriodOpen] = useState(false);
  const periodRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!periodOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!periodRef.current?.contains(e.target as Node)) setPeriodOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [periodOpen]);
  const invoices = usePoll(listInvoices, SHELL_POLL_MS);

  // The Demo button exists only for finance admins (R-41; a missing role fails safe) and only when the dev-only
  // demo console answers (404 outside development, 403 for anyone else).
  // It drives Aurva's seeded Stripe sandbox, so a self-serve company never gets it (and the probe isn't made).
  // A user with no `tenant` (an older /auth/me) is the seeded workspace.
  const financeAdmin = user.role === "finance_admin" && user.tenant?.source !== "self_serve";
  useEffect(() => {
    if (!financeAdmin) return;
    let cancelled = false;
    demoProgress()
      .then(() => !cancelled && setDemoAvailable(true))
      .catch(() => !cancelled && setDemoAvailable(false));
    return () => {
      cancelled = true;
    };
  }, [financeAdmin]);
  const showDemo = financeAdmin && demoAvailable;

  // First-time walkthrough: opens once per browser for the demo's finance admin; re-openable from the account menu.
  const [tourOpen, setTourOpen] = useState(false);
  useEffect(() => {
    if (!showDemo) return;
    try {
      if (window.localStorage.getItem(TOUR_KEY) !== "done") setTourOpen(true);
    } catch {
      /* storage blocked: no automatic tour */
    }
  }, [showDemo]);

  // "Get started" while a self-serve company is still onboarding. Checked on each navigation until steps 1–4 are
  // done, then never again this session (a finished company doesn't un-finish by browsing).
  const selfServe = onboards(user);
  const [onboarded, setOnboarded] = useState<boolean | null>(null);
  useEffect(() => {
    if (!selfServe || onboarded) return;
    let cancelled = false;
    loadOnboardingState(user)
      .then((state) => !cancelled && setOnboarded(state.complete))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [selfServe, onboarded, user, pathname]);
  const getStarted = selfServe && onboarded === false;

  // Presenting mode (UX spec §11): `?present=1` or the P key.
  usePresentingShortcut();

  useEffect(() => {
    if (margin.error?.status === 401 || invoices.error?.status === 401) onSessionExpired?.();
  }, [margin.error, invoices.error, onSessionExpired]);

  // Hide the demo console; focus goes back to the Demo button if it was inside the panel (now inert).
  const closeDemo = useCallback(() => {
    setDemoOpen(false);
    if (demoRef.current?.contains(document.activeElement)) demoBtnRef.current?.focus();
  }, []);

  // Close the off-canvas nav and the profile menu on navigation; keep the tab title in sync. Below 1280px the demo
  // console covers the page, so it steps aside too: the presenter navigated to show that page.
  useEffect(() => {
    setNavOpen(false);
    setMenuOpen(false);
    if (matchesNow(DEMO_OVERLAY_QUERY)) closeDemo();
  }, [pathname, closeDemo]);
  useEffect(() => {
    document.title = `${crumb ?? current.label} · MarginPulse`;
  }, [crumb, current.label]);

  // R-43: below 1024px the closed nav is inert (no tabbing into off-screen links) and the open nav is modal (the
  // page and demo panel behind it are inert). Focus moves in an effect, after `inert` has been updated.
  const narrow = useNarrowViewport();
  const navModal = narrow && navOpen;
  const restoreMenuFocus = useRef(false);
  const closeNav = useCallback((restoreFocus: boolean) => {
    restoreMenuFocus.current = restoreFocus;
    setNavOpen(false);
  }, []);

  useEffect(() => {
    if (navOpen) sidebarRef.current?.querySelector<HTMLElement>(".nav a")?.focus();
    else if (restoreMenuFocus.current) {
      restoreMenuFocus.current = false;
      menuBtnRef.current?.focus();
    }
  }, [navOpen]);

  // Widening past 1024px turns the overlay back into the fixed sidebar.
  useEffect(() => {
    if (!narrow) setNavOpen(false);
  }, [narrow]);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!profileRef.current?.contains(e.target as Node)) setMenuOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [menuOpen]);

  // Escape closes the innermost open surface; Tab stays inside the sidebar while it is an overlay.
  const onShellKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.defaultPrevented) return; // e.g. Escape already closed a Drawer/Dialog (portalled, but bubbles here)
    if (e.key === "Escape") {
      if (menuOpen) {
        setMenuOpen(false);
        profileBtnRef.current?.focus();
      } else if (navOpen) closeNav(true);
      else if (demoOpen) {
        setDemoOpen(false);
        demoBtnRef.current?.focus();
      } else return;
      e.preventDefault();
      return;
    }
    if (e.key === "Tab" && navOpen && sidebarRef.current) {
      const items = Array.from(sidebarRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  };

  const belowFloor = margin.data?.totals.below_floor_count ?? 0;
  const held = invoices.data?.held_count ?? 0;
  const mode = margin.data?.policy.enforcement_mode;
  const shownPeriod = margin.data?.period;
  const role = roleLabel(user.role);
  const shellValue = useMemo(() => ({ user, setCrumb }), [user]);
  const domain = user.email.includes("@") ? user.email.split("@")[1] : "";

  const badgeFor = (id: string): { count: number; sr: string } | null => {
    if (id === "pulse" && belowFloor > 0) return { count: belowFloor, sr: `, ${belowFloor} below floor` };
    if (id === "invoices" && held > 0) return { count: held, sr: `, ${held} held` };
    return null;
  };

  const crumbs: { label: string; href?: string }[] = [{ label: humanize(user.customer_id), href: "/dashboard" }];
  if (crumb) crumbs.push({ label: current.label, href: current.href }, { label: crumb });
  else crumbs.push({ label: current.label });

  const shellClass = ["shell", navOpen ? "nav-open" : "", demoOpen && showDemo ? "demo-open" : ""].filter(Boolean).join(" ");

  return (
    <ShellContext.Provider value={shellValue}>
      <ToastProvider>
        <CheckoutReturn />
        <a className="skip" href="#main">
          Skip to content
        </a>
        <div className={shellClass} onKeyDown={onShellKeyDown}>
          <aside className="sidebar" id="sidebar" aria-label="Sidebar" ref={sidebarRef} inert={narrow && !navOpen}>
            <Link className="brand" href="/dashboard" aria-label="MarginPulse home">
              <Brand />
            </Link>
            <div className="workspace">
              <span className="ws-mark">
                <Icon name="wave" />
              </span>
              <span className="ws-text">
                <strong>{humanize(user.customer_id)}</strong>
                {domain ? <span>{domain}</span> : null}
              </span>
            </div>
            <nav className="nav" aria-label="Main">
              {navGroups(getStarted).map((group) => (
                <div key={group.label}>
                  <div className="nav-label">{group.label}</div>
                  <ul>
                    {group.items.map((item) => {
                      const badge = badgeFor(item.id);
                      return (
                        <li key={item.id}>
                          <Link
                            href={item.href}
                            data-tip={item.label}
                            aria-current={item.id === current.id || (item.id === "setup" && (current.id === "plans" || current.id === "import")) ? "page" : undefined}
                            onClick={() => setNavOpen(false)}
                          >
                            <Icon name={item.icon} />
                            <span className="nav-text">{item.label}</span>
                            {badge ? (
                              <span className="nav-badge crit" aria-hidden="true">
                                {badge.count}
                              </span>
                            ) : null}
                            {badge ? <span className="sr-only">{badge.sr}</span> : null}
                          </Link>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))}
            </nav>
            <Link className="side-home" href="/" data-tip="Home page">
              <Icon name="arrowL" />
              <span className="nav-text">Home page</span>
            </Link>
            <div className="side-bottom" ref={profileRef}>
              {menuOpen ? (
                <div className="popover" id="profile-menu" role="group" aria-label="Account">
                  <div className="pop-head">
                    <strong>{user.email}</strong>
                    <span className="small muted">{role ? `${role} · ` : ""}{humanize(user.customer_id)}</span>
                  </div>
                  {showDemo ? (
                    <button
                      type="button"
                      className="pop-item"
                      onClick={() => {
                        setMenuOpen(false);
                        setTourOpen(true);
                      }}
                    >
                      <Icon name="play" />
                      <span className="pi-text">Take the tour</span>
                    </button>
                  ) : null}
                  <Link className="pop-item" href="/" onClick={() => setMenuOpen(false)}>
                    <Icon name="arrowL" />
                    <span className="pi-text">Home page</span>
                  </Link>
                  <button
                    type="button"
                    className="pop-item"
                    onClick={() => {
                      setMenuOpen(false);
                      onSignOut();
                    }}
                  >
                    <Icon name="logout" />
                    <span className="pi-text">Sign out</span>
                  </button>
                </div>
              ) : null}
              <button
                ref={profileBtnRef}
                type="button"
                className="profile-btn"
                aria-haspopup="true"
                aria-expanded={menuOpen}
                aria-controls="profile-menu"
                onClick={() => setMenuOpen((open) => !open)}
              >
                <span className={`avatar${user.role === "deal_desk" ? " sales" : ""}`}>
                  <Icon name="user" />
                </span>
                <span className="profile-text">
                  <strong>{user.email}</strong>
                  <span>{role ?? "Signed in"}</span>
                </span>
                <Icon name="chevU" />
              </button>
            </div>
          </aside>
          <div className="nav-scrim" onClick={() => closeNav(false)} aria-hidden="true" />

          <div className="main-wrap" inert={navModal}>
            <header className="topbar">
              <button
                ref={menuBtnRef}
                type="button"
                className="icon-btn menu-btn"
                aria-label="Open navigation"
                aria-expanded={navOpen}
                aria-controls="sidebar"
                onClick={() => setNavOpen((open) => !open)}
              >
                <Icon name="menu" />
              </button>
              <nav className="crumbs" aria-label="Breadcrumb">
                <ol>
                  {crumbs.map((c, i) => (
                    <li key={`${c.label}-${i}`}>
                      {i === crumbs.length - 1 ? (
                        <span aria-current="page">{c.label}</span>
                      ) : (
                        <Link href={c.href ?? "/dashboard"}>{c.label}</Link>
                      )}
                    </li>
                  ))}
                </ol>
              </nav>
              <div className="top-right">
                {shownPeriod?.start != null && shownPeriod?.end != null ? (
                  <div className="period-menu" ref={periodRef}>
                    <button
                      type="button"
                      className="chip chip-period period-btn"
                      aria-haspopup="listbox"
                      aria-expanded={periodOpen}
                      onClick={() => setPeriodOpen((open) => !open)}
                    >
                      <Icon name="calendar" />
                      <span>
                        {period === "previous" ? "Previous period" : "Period"} {periodLabel(shownPeriod.start, shownPeriod.end)}
                      </span>
                      <Icon name="chevD" />
                    </button>
                    {periodOpen ? (
                      <ul className="period-list" role="listbox" aria-label="Billing period">
                        {(["current", "previous"] as const).map((key) => {
                          // The shown range belongs to the selected period; derive the other one from it.
                          const [s0, e0] = shownPeriod.start != null && shownPeriod.end != null
                            ? key === period
                              ? [shownPeriod.start, shownPeriod.end]
                              : key === "previous"
                                ? previousPeriod(shownPeriod.start, shownPeriod.end)
                                : [shownPeriod.end, shownPeriod.end + (shownPeriod.end - shownPeriod.start)]
                            : [0, 0];
                          return (
                            <li key={key} role="option" aria-selected={key === period}>
                              <button
                                type="button"
                                onClick={() => {
                                  setPeriod(key);
                                  setPeriodOpen(false);
                                }}
                              >
                                <strong>{key === "current" ? "Current period" : "Previous period"}</strong>
                                <span>{periodLabel(s0, e0)}</span>
                              </button>
                            </li>
                          );
                        })}
                      </ul>
                    ) : null}
                  </div>
                ) : null}
                {mode ? (
                  <Link
                    href="/dashboard/setup"
                    className={`chip chip-mode mode-${mode} tip-below tip-left`}
                    data-tip={modeTip(mode, user.tenant?.source === "self_serve")}
                    aria-label={`Mode: ${mode === "shadow" ? "Shadow" : "Enforcing"}. Change in Setup.`}
                  >
                    <Icon name={mode === "shadow" ? "eye" : "shield"} />
                    <span className="mode-text">{mode === "shadow" ? "Shadow" : "Enforcing"}</span>
                  </Link>
                ) : null}
                {/* Margin Pulse (S1) shows its own, for the page's 3 s poll: one indicator per page, never two that disagree. */}
                {pathname === "/dashboard" ? null : <LiveIndicator updatedAt={margin.updatedAt} error={margin.error} />}
                {role ? (
                  <span className="chip chip-role">
                    <Icon name="user" />
                    <span className="sr-only">Role: </span>
                    <span className="role-text">{role}</span>
                  </span>
                ) : null}
                {showDemo ? (
                  <button
                    ref={demoBtnRef}
                    type="button"
                    className="btn btn-secondary btn-sm btn-demo"
                    aria-label="Demo console"
                    aria-expanded={demoOpen}
                    aria-controls="demo"
                    onClick={() => setDemoOpen((open) => !open)}
                  >
                    <Icon name="terminal" />
                    <span className="demo-text">Demo</span>
                  </button>
                ) : null}
              </div>
            </header>
            <main id="main" className="page" tabIndex={-1}>
              {children}
            </main>
          </div>

          {showDemo ? (
            <aside className="demo" id="demo" aria-labelledby="demo-title" ref={demoRef} inert={!demoOpen || navModal}>
              <div className="demo-head">
                <div>
                  <h2 id="demo-title">Demo console</h2>
                  <p>Development builds only. Drives the live demo end to end.</p>
                </div>
                <button
                  type="button"
                  className="icon-btn sm"
                  aria-label="Close demo console"
                  onClick={() => {
                    setDemoOpen(false);
                    demoBtnRef.current?.focus();
                  }}
                >
                  <Icon name="x" />
                </button>
              </div>
              <div className="demo-body">{demoConsole ?? <DemoConsole onClose={closeDemo} />}</div>
            </aside>
          ) : null}
          {tourOpen && showDemo ? (
            <Walkthrough
              onClose={() => setTourOpen(false)}
              onOpenDemo={() => {
                setDemoOpen(true);
              }}
            />
          ) : null}
        </div>
      </ToastProvider>
    </ShellContext.Provider>
  );
}
