import { Suspense } from "react";
import { PolicyExplorer } from "@/components/policy-explorer";

export default function PoliciesPage() {
  return <Suspense fallback={<p role="status">Loading synthetic policies…</p>}><PolicyExplorer /></Suspense>;
}
