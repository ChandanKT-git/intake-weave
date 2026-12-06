import { Suspense } from "react";
import { ReferralQueue } from "@/components/referral-queue";
import Loading from "@/app/loading";

export default function ReferralsPage() {
  return <Suspense fallback={<Loading />}><ReferralQueue /></Suspense>;
}
