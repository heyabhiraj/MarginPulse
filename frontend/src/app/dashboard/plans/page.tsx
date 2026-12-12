"use client";

import { SettingsTabs } from "../../../components/SettingsTabs";
import { PlansScreen } from "./_plans/PlansScreen";

/** S-Plans — `/dashboard/plans`: the company's plans, the plan builder and links to the prices in Stripe. */
export default function PlansPage() {
  return (
    <>
      <SettingsTabs />
      <PlansScreen />
    </>
  );
}
