"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { components } from "@/lib/api-types";
import "@/styles/operations.css";

const categories = ["ingestion", "ocr", "classification", "extraction", "normalization", "retrieval", "validation", "agent", "workflow"];
type FailureList = components["schemas"]["FailureList"];

export function FailureExplorer() {
  const params = useSearchParams();
  const router = useRouter();
  const category = categories.includes(params.get("category") || "") ? params.get("category")! : "";
  const n = Number(params.get("page") || 1);
  const page = Number.isSafeInteger(n) && n > 0 ? n : 1;
  const query = new URLSearchParams({ page: String(page), page_size: "25" });
  if (category) query.set("category", category);
  const failures = useQuery({ queryKey: ["failures", query.toString()], queryFn: ({ signal }) => api<FailureList>(`/api/failures?${query}`, { signal }) });
  function change(nextCategory: string, nextPage = 1) {
    const next = new URLSearchParams();
    if (nextCategory) next.set("category", nextCategory);
    if (nextPage > 1) next.set("page", String(nextPage));
    router.push(`/failures${next.size ? `?${next}` : ""}`, { scroll: false });
  }
  return <>
    <div className="page-header"><div><h1>Failure explorer</h1><p>Recorded failed attempts and rejected candidates, not fabricated examples.</p></div><Button variant="secondary" disabled={failures.isFetching} onClick={() => void failures.refetch()}><RefreshCw size={16} aria-hidden="true" />Refresh failures</Button></div>
    <nav className="status-strip" aria-label="Failure categories"><button className="status-filter" aria-current={!category ? "true" : undefined} onClick={() => change("")}>All categories</button>{categories.map((c) => <button className="status-filter" aria-current={c === category ? "true" : undefined} key={c} onClick={() => change(c)}>{c === "ocr" ? "OCR" : c}<span className="status-filter__count">{failures.data ? failures.data.categories.find((item) => item.category === c)?.count ?? 0 : "—"}</span></button>)}</nav>
    <p className="muted text-small">Each failed node attempt is counted once. Recovered attempts remain visible; a failure count is not a count of failed referrals.</p>
    {failures.isPending ? <p className="panel panel-body" role="status">Loading failure records…</p> : failures.isError ? <div className="panel state-panel" role="alert"><AlertCircle size={24} /><h2>Failure records unavailable</h2><p>{failures.error.message}</p><Button variant="secondary" onClick={() => void failures.refetch()}>Retry loading</Button></div> : !failures.data.items.length ? <div className="panel state-panel"><AlertCircle size={28} aria-hidden="true" /><h2>No recorded failures{category ? ` in ${category}` : ""}</h2><p>Completed runs may still contain review findings. This view reports processing failures and rejected extraction candidates.</p></div> : <div className="panel"><ul className="record-list">{failures.data.items.map((failure) => {
      const source = new URLSearchParams({ run_id: failure.run_id });
      if (failure.document_version_id) source.set("version", failure.document_version_id);
      if (failure.page_number) source.set("page", String(failure.page_number));
      return <li key={failure.id} className="panel-body stack"><div className="inline"><span className="badge">{failure.category}</span><span className="muted text-small">{failure.kind.replaceAll("_", " ")}{failure.attempt ? ` / attempt ${failure.attempt}` : ""}</span><time className="text-small muted" dateTime={failure.created_at}>{new Date(failure.created_at).toLocaleString()}</time></div><p className="break-text">{failure.message}</p>{failure.field && <p className="text-small">Field: {failure.field.replaceAll("_", " ")}</p>}<div className="inline"><Link className="button button--secondary" href={`/traces?run_id=${failure.run_id}`}>Inspect trace</Link><Link className="button button--ghost" href={`/referrals/${failure.case_id}?${source}`}>Open referral evidence</Link></div></li>;
    })}</ul></div>}
    {failures.data && <div className="queue-pagination"><span>{failures.data.total} recorded events</span><div className="inline"><Button variant="secondary" disabled={page === 1} onClick={() => change(category, page - 1)}>Previous</Button><span>Page {page}</span><Button variant="secondary" disabled={page * 25 >= failures.data.total} onClick={() => change(category, page + 1)}>Next</Button></div></div>}
  </>;
}
