import { Suspense } from "react";
import { EvaluationExplorer } from "@/components/evaluation-explorer";

export default function EvaluationsPage() {
  return <Suspense fallback={<p role="status">Loading evaluations…</p>}><EvaluationExplorer /></Suspense>;
}
