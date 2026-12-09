import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "MarginPulse — Profitability intelligence",
  description: "See what drives customer-level SaaS margins and find your next pricing opportunity.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
