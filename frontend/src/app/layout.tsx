import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "MarginPulse — Margin Guard for per-minute voice AI",
  description:
    "Your voice agents are priced per minute. Your costs aren't. MarginPulse makes sure no minute is sold below cost and no invoice goes out wrong.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
