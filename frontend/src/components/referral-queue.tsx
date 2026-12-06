"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { AlertCircle, ArrowDownWideNarrow, ArrowUpWideNarrow, ChevronLeft, ChevronRight, FileStack, ListFilter, RefreshCw, Search, ScanLine } from "lucide-react";
import { api, type CaseList, type CaseStatus, type CaseSummary, type QueueStats } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { ReferralTable, ReferralTableSkeleton } from "@/components/referral-table";
import { PacketUpload } from "@/components/packet-upload";

const statuses: { label: string; value: string; count?: keyof QueueStats }[] = [
  { label: "All referrals", value: "all", count: "total" },
  { label: "Needs review", value: "Needs review", count: "needs_review" },
  { label: "Processing", value: "Processing", count: "processing" },
  { label: "Ready", value: "Ready", count: "ready" },
  { label: "Failed", value: "Failed", count: "failed" },
  { label: "Escalated", value: "Escalated", count: "escalated" },
  { label: "New", value: "New" },
];
const validSorts = ["updated_at", "patient_name", "service"];
const pageSize = 15;

function validDate(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return "";
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value ? value : "";
}

export function ReferralQueue() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const requestedStatus = searchParams.get("status") ?? "Needs review";
  const status = statuses.some((item) => item.value === requestedStatus) ? requestedStatus : "all";
  const q = searchParams.get("q") ?? "";
  const service = searchParams.get("service") ?? "";
  const fromDate = validDate(searchParams.get("from_date") ?? "");
  const toDate = validDate(searchParams.get("to_date") ?? "");
  const dateRangeInvalid = Boolean(fromDate && toDate && fromDate > toDate);
  const sort = validSorts.includes(searchParams.get("sort") ?? "") ? searchParams.get("sort")! : "updated_at";
  const order = searchParams.get("order") === "asc" ? "asc" : "desc";
  const parsedPage = Number(searchParams.get("page") ?? 1);
  const page = Number.isSafeInteger(parsedPage) && parsedPage > 0 ? parsedPage : 1;
  const params = new URLSearchParams({ sort, order, page: String(page), page_size: String(pageSize) });
  if (q) params.set("q", q);
  if (status !== "all") params.set("status", status);
  if (service) params.set("service", service);
  if (fromDate) params.set("from_date", fromDate);
  if (toDate) params.set("to_date", toDate);
  const queryString = params.toString();
  const queue = useQuery<CaseList>({
    queryKey: ["cases", queryString],
    queryFn: ({ signal }) => api<CaseList>(`/api/cases?${queryString}`, { signal }),
    enabled: !dateRangeInvalid,
    placeholderData: keepPreviousData,
    // Cases change while the queue is unmounted, so returning always refetches.
    refetchOnMount: "always",
    refetchInterval: (query) => {
      const data = query.state.data;
      return data && (data.stats.processing > 0 || data.items.some((item: CaseSummary) => (["New", "Processing"] as CaseStatus[]).includes(item.status))) ? 3000 : false;
    },
  });
  const data = queue.data;
  const activeProcessing = Boolean(data && (data.stats.processing > 0 || data.items.some((item: CaseSummary) => item.status === "New" || item.status === "Processing")));
  const filtered = Boolean(q || service || fromDate || toDate || status !== "all");
  const queueParams = new URLSearchParams(searchParams.toString());
  queueParams.delete("upload");
  const returnTo = `/${queueParams.size ? `?${queueParams}` : ""}`;

  function hrefFor(updates: Record<string, string>) {
    const next = new URLSearchParams(searchParams.toString());
    next.delete("upload");
    if (!("page" in updates)) next.delete("page");
    Object.entries(updates).forEach(([key, value]) => value ? next.set(key, value) : next.delete(key));
    return `/${next.size ? `?${next}` : ""}`;
  }
  function update(updates: Record<string, string>) { router.push(hrefFor(updates), { scroll: false }); }
  const clearHref = "/?status=all";
  const totalPages = data ? Math.max(1, Math.ceil(data.total / pageSize)) : 1;
  const serviceOptions = [...new Set([...(data?.services ?? []), ...(service ? [service] : [])])];

  return <>
    <div className="page-header"><div><h1>Referrals</h1><p>Review incoming packets, resolve findings, and prepare the next step.</p></div><div className="page-header__meta" aria-live="polite">{activeProcessing ? <><ScanLine size={16} aria-hidden="true" />Processing updates automatically</> : <><FileStack size={16} aria-hidden="true" />Referral queue</>}</div></div>
    <nav className="status-strip" aria-label="Filter referrals by status">{statuses.map((item) => {
      const count = data && item.count ? data.stats[item.count] : undefined;
      return <Link key={item.value} href={hrefFor({ status: item.value })} scroll={false} className="status-filter" aria-current={status === item.value ? "true" : undefined}>{item.label}{typeof count === "number" && <span className="status-filter__count">{count}</span>}</Link>;
    })}</nav>
    {data && <div className="operations-summary" aria-label="Workspace processing measurements"><p><span className="muted">Mean measured node time</span><strong className="tabular">{data.stats.mean_processing_ms === null ? "Not measured" : `${Math.round(data.stats.mean_processing_ms).toLocaleString()} ms`}</strong></p><p><span className="muted">Common recorded findings</span><span>{data.stats.common_findings.length ? data.stats.common_findings.slice(0, 3).map((finding) => `${finding.category} (${finding.count})`).join(", ") : "No recorded findings"}</span></p></div>}
    <div className="queue-filters">
      <div className="field-group"><label htmlFor="queue-search">Find a referral</label><form key={q} className="search-form" onSubmit={(event) => { event.preventDefault(); update({ q: String(new FormData(event.currentTarget).get("q") ?? "").trim() }); }}><div className="search-input"><Search size={18} aria-hidden="true" /><input className="field" id="queue-search" name="q" type="search" defaultValue={q} placeholder="Patient name or reference" autoComplete="off" /></div><Button variant="secondary" type="submit">Search</Button></form></div>
      <div className="field-group"><label htmlFor="queue-service">Service</label><select id="queue-service" name="service" className="field" value={service} onChange={(event) => update({ service: event.target.value })}><option value="">All services</option>{serviceOptions.map((item: string) => <option key={item} value={item}>{item}</option>)}</select></div>
      <form key={`${fromDate}:${toDate}`} className="date-filter" onSubmit={(event) => { event.preventDefault(); const form = new FormData(event.currentTarget); const from = String(form.get("from_date") ?? ""); const to = String(form.get("to_date") ?? ""); if (from && to && from > to) { const input = event.currentTarget.elements.namedItem("to_date") as HTMLInputElement; input.setCustomValidity("Choose an end date on or after the start date."); input.reportValidity(); return; } update({ from_date: from, to_date: to }); }}>
        <div className="date-range"><div className="field-group"><label htmlFor="queue-from">From date</label><input className="field" id="queue-from" name="from_date" aria-label="From date" type="date" defaultValue={fromDate} onChange={(event) => { const input = event.currentTarget.form?.elements.namedItem("to_date") as HTMLInputElement | null; input?.setCustomValidity(""); }} /></div><div className="field-group"><label htmlFor="queue-to">To date</label><input className="field" id="queue-to" name="to_date" aria-label="To date" type="date" defaultValue={toDate} onChange={(event) => event.currentTarget.setCustomValidity("")} /></div></div><Button variant="secondary" type="submit" size="icon" aria-label="Apply date range"><ListFilter size={18} aria-hidden="true" /><span className="date-apply-label">Apply dates</span></Button>
      </form>
    </div>
    {dateRangeInvalid && <div className="inline-alert" role="alert"><AlertCircle size={18} /><p>The end date must be on or after the start date. Correct the range and apply it to load referrals.</p></div>}
    <div className="queue-toolbar"><div className="inline"><span className="muted" aria-live="polite">{data ? `${data.total} ${data.total === 1 ? "referral" : "referrals"}${filtered ? " matching filters" : " in the queue"}` : "Queue results"}</span>{filtered && <Button asChild variant="ghost"><Link href={clearHref} scroll={false}>Clear filters</Link></Button>}</div><div className="sort-control"><label htmlFor="queue-sort" className="muted">Sort by</label><select id="queue-sort" name="sort" className="field" value={sort} onChange={(event) => update({ sort: event.target.value })}><option value="updated_at">Last updated</option><option value="patient_name">Patient name</option><option value="service">Service</option></select><Button variant="secondary" size="icon" aria-label={`Sort ${order === "desc" ? "ascending" : "descending"}`} title={order === "desc" ? "Descending; switch to ascending" : "Ascending; switch to descending"} onClick={() => update({ order: order === "desc" ? "asc" : "desc" })}>{order === "desc" ? <ArrowDownWideNarrow size={18} aria-hidden="true" /> : <ArrowUpWideNarrow size={18} aria-hidden="true" />}</Button><Button variant="ghost" size="icon" aria-label="Refresh referrals" disabled={queue.isFetching || dateRangeInvalid} onClick={() => void queue.refetch()}><RefreshCw size={17} className={queue.isFetching ? "busy-icon" : ""} aria-hidden="true" /></Button></div></div>
    {queue.isError && data && <div className="inline-alert" role="alert"><AlertCircle size={18} aria-hidden="true" /><div><strong>Updates are unavailable.</strong><p>{queue.error.message} Previously loaded results are shown below.</p></div><Button variant="secondary" onClick={() => void queue.refetch()}>Retry</Button></div>}
    <div aria-busy={queue.isFetching}>
      {dateRangeInvalid ? <div className="panel state-panel"><ListFilter size={28} aria-hidden="true" /><h2>Check the date range</h2><p>Apply a valid date range to see matching referrals.</p></div> : queue.isPending ? <ReferralTableSkeleton /> : queue.isError && !data ? <div className="panel state-panel" role="alert"><AlertCircle size={30} aria-hidden="true" /><h2>Couldn’t load referrals</h2><p>{queue.error.message}</p><Button variant="secondary" onClick={() => void queue.refetch()} disabled={queue.isFetching}><RefreshCw size={16} aria-hidden="true" />Try again</Button></div> : data?.items.length ? <ReferralTable items={data.items} returnTo={returnTo} /> : data ? <div className="panel state-panel"><FileStack size={32} strokeWidth={1.5} aria-hidden="true" /><h2>{data.stats.total === 0 ? "Your queue starts with a packet" : page > 1 ? "No referrals on this page" : "No referrals match these filters"}</h2><p>{data.stats.total === 0 ? "Upload synthetic referral documents to create the first referral. Each packet stays together in one case." : "Try another status, service, or date range to find the referral you need."}</p><Button asChild variant="secondary"><Link href={data.stats.total === 0 ? `${returnTo}${queueParams.size ? "&" : "?"}upload=1` : page > 1 ? hrefFor({ page: "1" }) : clearHref} scroll={false}>{data.stats.total === 0 ? "Choose a packet" : page > 1 ? "Back to first page" : "Clear filters"}</Link></Button></div> : null}
    </div>
    {data && !dateRangeInvalid && <div className="queue-pagination"><span>{data.total === 0 ? "No results" : data.items.length ? `Showing ${(page - 1) * pageSize + 1}–${(page - 1) * pageSize + data.items.length} of ${data.total}` : `Page ${page} has no results`}</span><div className="inline"><span className="tabular">Page {page} of {totalPages}</span><Button variant="secondary" size="icon" aria-label="Previous page" disabled={page <= 1 || queue.isPlaceholderData} onClick={() => update({ page: String(page - 1) })}><ChevronLeft size={18} aria-hidden="true" /></Button><Button variant="secondary" size="icon" aria-label="Next page" disabled={page >= totalPages || queue.isPlaceholderData} onClick={() => update({ page: String(page + 1) })}><ChevronRight size={18} aria-hidden="true" /></Button></div></div>}
    <PacketUpload open={searchParams.get("upload") === "1"} onOpenChange={(open) => { if (!open) router.replace(returnTo, { scroll: false }); }} returnTo={returnTo} />
  </>;
}
