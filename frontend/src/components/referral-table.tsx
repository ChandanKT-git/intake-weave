"use client";

import Link from "next/link";
import { ArrowUpRight, Files, FileSearch } from "lucide-react";
import type { CaseSummary } from "@/lib/api";
import { StatusBadge } from "@/components/ui/status-badge";

function updatedAt(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return { date: "Date unavailable", time: "" };
  return {
    date: new Intl.DateTimeFormat("en", { month: "short", day: "numeric", year: "numeric" }).format(date),
    time: new Intl.DateTimeFormat("en", { hour: "numeric", minute: "2-digit" }).format(date),
  };
}

export function ReferralTable({ items, returnTo }: { items: CaseSummary[]; returnTo: string }) {
  const href = (item: CaseSummary) => `/referrals/${encodeURIComponent(item.id)}?returnTo=${encodeURIComponent(returnTo)}`;
  return <>
    <div className="panel desktop-referrals">
      <table className="referral-table">
        <caption className="sr-only">Referrals matching the current filters. Findings are unresolved findings reported by the API, not a separate approval blocker count.</caption>
        <thead><tr><th scope="col">Patient / reference</th><th scope="col">Service</th><th scope="col">Status</th><th scope="col">Sources</th><th scope="col">Findings</th><th scope="col">Updated</th><th scope="col"><span className="sr-only">Open referral</span></th></tr></thead>
        <tbody>{items.map((item: CaseSummary) => {
          const updated = updatedAt(item.updated_at);
          const name = item.patient_name || "Patient not identified";
          return <tr key={item.id}>
            <td><Link className="patient-link" href={href(item)}>{name}</Link><span className="patient-reference">{item.reference}</span></td>
            <td>{item.service || <span className="muted">Not identified</span>}</td>
            <td><StatusBadge status={item.status} />{item.processing_stage && item.status === "Processing" && <span className="patient-reference">{item.processing_stage}</span>}</td>
            <td><span className="document-count"><Files size={15} className="muted" aria-hidden="true" />{item.document_count}<span className="sr-only"> source documents</span></span></td>
            <td><span className={`finding-count ${item.open_finding_count > 0 ? "finding-count--open" : "muted"}`}>{item.open_finding_count > 0 && <FileSearch size={15} aria-hidden="true" />}{item.open_finding_count}<span className="sr-only"> open findings</span></span></td>
            <td><time className="table-time" dateTime={item.updated_at}><span>{updated.date}</span><span className="muted">{updated.time}</span></time></td>
            <td><Link className="row-action" href={href(item)} aria-label={`Open referral ${item.reference} for ${name}`}><ArrowUpRight size={19} aria-hidden="true" /></Link></td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    <div className="panel mobile-referrals" aria-label="Referrals matching current filters">{items.map((item: CaseSummary) => {
      const updated = updatedAt(item.updated_at);
      const name = item.patient_name || "Patient not identified";
      return <article className="mobile-referral" key={item.id} aria-label={`${name}, ${item.reference}`}>
        <div className="mobile-referral__head"><div><Link className="patient-link" href={href(item)}>{name}</Link><span className="patient-reference">{item.reference}</span></div><Link className="row-action" href={href(item)} aria-label={`Open referral ${item.reference}`}><ArrowUpRight size={20} aria-hidden="true" /></Link></div>
        <dl><div><dt>Service</dt><dd>{item.service || "Not identified"}</dd></div><div><dt>Source documents</dt><dd className="tabular">{item.document_count}</dd></div><div><dt>Open findings</dt><dd className="tabular">{item.open_finding_count}</dd></div></dl>
        <div className="mobile-referral__footer"><StatusBadge status={item.status} /><time className="muted" dateTime={item.updated_at}>Updated {updated.date}, {updated.time}</time></div>
        {item.processing_stage && item.status === "Processing" && <p className="muted text-small">{item.processing_stage}</p>}
      </article>;
    })}</div>
  </>;
}

export function ReferralTableSkeleton() {
  return <div className="panel" role="status" aria-label="Loading referrals"><span className="sr-only">Loading referrals…</span>{Array.from({ length: 6 }, (_, index) => <div className="skeleton-line" key={index} aria-hidden="true"><div className="stack"><div className="skeleton skeleton--long" /><div className="skeleton skeleton--short" /></div><div className="skeleton" /><div className="skeleton" /><div className="skeleton" /></div>)}</div>;
}
