import { Suspense } from "react";
import type { Metadata } from "next";
import { CaseWorkspace } from "@/components/case-workspace";
import "@/styles/workbench.css";

export const metadata: Metadata = { title: "Referral review" };

export default async function ReferralPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <Suspense fallback={<div className="state-panel" role="status">Loading referral…</div>}><CaseWorkspace id={id} /></Suspense>;
}
