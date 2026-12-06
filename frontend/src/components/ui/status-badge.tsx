import { CircleAlert, CircleCheck, CircleX, Clock3, FilePlus2, ScanLine } from "lucide-react";
import type { CaseStatus } from "@/lib/api";

const icons = {
  New: FilePlus2,
  Processing: ScanLine,
  "Needs review": CircleAlert,
  Ready: CircleCheck,
  Failed: CircleX,
  Escalated: Clock3,
};

export function StatusBadge({ status }: { status: CaseStatus }) {
  const Icon = icons[status as keyof typeof icons] ?? CircleAlert;
  return <span className={`badge ${status === "Ready" ? "badge--success" : status === "Needs review" ? "badge--review" : ""}`}><Icon size={14} aria-hidden="true" />{status}</span>;
}
