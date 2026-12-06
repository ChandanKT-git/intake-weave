import { ReferralTableSkeleton } from "@/components/referral-table";

export default function Loading() {
  return <><div className="page-header"><div><h1>Referrals</h1><p>Review incoming packets, resolve findings, and prepare the next step.</p></div></div><ReferralTableSkeleton /></>;
}
