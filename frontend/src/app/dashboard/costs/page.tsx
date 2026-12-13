"use client";

import { SettingsTabs } from "../../../components/SettingsTabs";
import { CostsScreen } from "./CostsScreen";

/** `/dashboard/costs`: the rate card (token prices) and read-only provider checks. */
export default function CostsPage() {
  return (
    <>
      <SettingsTabs />
      <CostsScreen />
    </>
  );
}
