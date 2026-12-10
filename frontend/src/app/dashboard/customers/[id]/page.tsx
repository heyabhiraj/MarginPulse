"use client";

import { useParams } from "next/navigation";

import { CustomerDetail } from "../../_pulse/detail";

/** S2 — `/dashboard/customers/[id]`. Keyed by id so moving between customers never shows the previous one. */
export default function CustomerPage() {
  const params = useParams<{ id: string | string[] }>();
  const raw = params?.id;
  const id = Array.isArray(raw) ? raw[0] : (raw ?? "");
  return <CustomerDetail key={id} id={id} />;
}
