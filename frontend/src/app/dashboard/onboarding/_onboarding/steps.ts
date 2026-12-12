/**
 * Onboarding (self-serve spec §10): five steps from a Stripe test key to the first margin number. Which step is done
 * comes from the live API, never from local state, so the wizard, the dashboard redirect and the sidebar agree.
 */
import { getMarginCustomers, getPlans, getSetupStatus, getStripeConnection } from "../../../../lib/api";
import type { Me, PlanList, SetupStatus, StripeConnection } from "../../../../lib/types";

export type StepNo = 1 | 2 | 3 | 4 | 5;
export type StepDone = [boolean, boolean, boolean, boolean, boolean];
export type OnboardingInput = { me: Me; connection: StripeConnection; plans: PlanList; customers: number; status: SetupStatus };
export type OnboardingState = { current: StepNo; done: StepDone; complete: boolean };

export const STEPS: { n: StepNo; title: string }[] = [
  { n: 1, title: "Connect Stripe" },
  { n: 2, title: "Pick your unit and price" },
  { n: 3, title: "Add a customer" },
  { n: 4, title: "Send a first usage event" },
  { n: 5, title: "Go live" },
];

/**
 * What a restricted key (`rk_test_…`) needs (self-serve spec §3). Account is optional: without it Stripe can't
 * tell MarginPulse the account's name, so the optional label is shown instead (spike T0 Q8).
 */
export const STRIPE_PERMISSIONS = {
  write: [
    "Customers",
    "Products",
    "Prices",
    "Subscriptions",
    "Invoices",
    "Invoice items",
    "Checkout Sessions",
    "Billing meters",
    "meter events",
    "meter event adjustments",
    "billing alerts",
    "Billing Portal",
    "Quotes",
    "Coupons",
    "Subscription Schedules",
    "Test clocks",
  ],
  read: ["Events", "Account (optional)"],
} as const;

/**
 * Steps 1–4 are the setup a company needs before MarginPulse can show a margin; step 5 (Enforce) is a choice, so
 * `complete` ignores it. 1 = Stripe connected (a seeded workspace runs on the platform key), 2 = at least one plan,
 * 3 = at least one customer, 4 = the first usage event arrived, 5 = Enforce. `current` is the first unfinished
 * step of 1–4, else 5.
 */
export function onboardingState({ me, connection, plans, customers, status }: OnboardingInput): OnboardingState {
  const seeded = me.tenant?.source === "seeded";
  const firstCall = status.checks.find((c) => c.key === "first_call");
  const done: StepDone = [
    connection.connected || seeded,
    plans.plans.length >= 1,
    customers >= 1,
    Boolean(firstCall?.ok),
    status.mode === "enforce",
  ];
  const open = done.slice(0, 4).findIndex((d) => !d);
  return { current: open === -1 ? 5 : ((open + 1) as StepNo), done, complete: open === -1 };
}

/** The live state, read fresh (four GETs in parallel). Used by the Margin Pulse redirect and the sidebar. */
export async function loadOnboardingState(me: Me): Promise<OnboardingState> {
  const [connection, plans, margin, status] = await Promise.all([
    getStripeConnection(),
    getPlans(),
    getMarginCustomers(),
    getSetupStatus(),
  ]);
  return onboardingState({ me, connection, plans, customers: margin.customers.length, status });
}

/** Only self-serve companies onboard here; seeded workspaces are set up with `make stripe-bootstrap`. */
export const onboards = (me: Me | null | undefined) => me?.tenant?.source === "self_serve";
