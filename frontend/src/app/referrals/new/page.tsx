import { redirect } from "next/navigation";

export default function NewReferralPage() {
  redirect("/?upload=1");
}
