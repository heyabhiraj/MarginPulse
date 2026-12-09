import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "MarginPulse — Customer profitability, made clearer",
  description: "Understand customer-level margins, find cost signals, and explore pricing scenarios with MarginPulse.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
