"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { DealDesk } from "./_desk/DealDesk";

/** Reads the prefill (`?customer=&kind=`, linked from Customer detail) and keys the desk by it. */
function DealDeskFromUrl() {
  const params = useSearchParams();
  const customer = params.get("customer");
  const kind = params.get("kind");
  return <DealDesk key={`${customer ?? ""}|${kind ?? ""}`} initialCustomer={customer} initialKind={kind} />;
}

/** S3 — `/dashboard/deals`. `useSearchParams` needs a Suspense boundary for the static build. */
export default function DealsPage() {
  return (
    <Suspense fallback={<h1 className="sr-only">Deal Desk</h1>}>
      <DealDeskFromUrl />
    </Suspense>
  );
}
