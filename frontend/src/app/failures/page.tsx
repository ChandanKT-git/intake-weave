import { Suspense } from "react";
import { FailureExplorer } from "@/components/failure-explorer";

export default function FailuresPage() {
  return <Suspense fallback={<p role="status">Loading recorded failures…</p>}><FailureExplorer /></Suspense>;
}
