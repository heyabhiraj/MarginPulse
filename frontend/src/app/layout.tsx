import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "MarginPulse — never sell a unit below cost",
  description:
    "You bill per minute, token or request on Stripe. Your costs aren't flat. MarginPulse makes sure no unit is sold below cost and no usage invoice goes out wrong.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
