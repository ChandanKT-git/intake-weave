import { Suspense } from "react";
import { TraceExplorer } from "@/components/trace-explorer";

export default function TracesPage() {
  return <Suspense fallback={<p role="status">Loading processing traces…</p>}><TraceExplorer /></Suspense>;
}
