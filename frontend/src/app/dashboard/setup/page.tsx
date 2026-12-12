"use client";

import { SettingsTabs } from "../../../components/SettingsTabs";
import { SetupScreen } from "./_setup/SetupScreen";

/** S6 — `/dashboard/setup`: get MarginPulse running in 4 steps (live checks, snippets, mode, Checkout). */
export default function SetupPage() {
  return (
    <>
      <SettingsTabs />
      <SetupScreen />
    </>
  );
}
