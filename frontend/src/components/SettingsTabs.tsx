"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const TABS = [
  { href: "/dashboard/setup", label: "Setup" },
  { href: "/dashboard/plans", label: "Plans" },
  { href: "/dashboard/costs", label: "Costs" },
  { href: "/dashboard/import", label: "CSV check" },
];

/** One "Settings" area instead of three sidebar items: Setup, Plans and the CSV check share this tab bar. */
export function SettingsTabs() {
  const pathname = usePathname() ?? "";
  return (
    <nav className="settings-tabs" aria-label="Settings">
      {TABS.map((tab) => (
        <Link key={tab.href} href={tab.href} aria-current={pathname === tab.href || pathname.startsWith(`${tab.href}/`) ? "page" : undefined}>
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
