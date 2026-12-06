"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { components } from "@/lib/api-types";
import "@/styles/operations.css";

type RunList = components["schemas"]["RunList"];
type RunDetail = components["schemas"]["RunDetail"];
type CaseDetail = components["schemas"]["CaseDetail"];

export function TraceExplorer() {
  const params = useSearchParams();
  const router = useRouter();
  const selected = params.get("run_id");
  const caseId = params.get("case_id");
  const parsedPage = Number(params.get("page") || 1);
  const page = Number.isSafeInteger(parsedPage) && parsedPage > 0 ? parsedPage : 1;
  const pageSize = 5;
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (caseId) query.set("case_id", caseId);
  const runs = useQuery({ queryKey: ["runs", query.toString()], queryFn: ({ signal }) => api<RunList>(`/api/runs?${query}`, { signal }), refetchInterval: (q) => q.state.data?.items.some((r) => ["running", "queued"].includes(r.status)) ? 3000 : false });
  function choose(updates: Record<string, string>) {
    const next = new URLSearchParams(params.toString());
    Object.entries(updates).forEach(([key, value]) => value ? next.set(key, value) : next.delete(key));
    router.push(`/traces?${next}`, { scroll: false });
  }
  return <>
    <div className="page-header"><div><h1>Processing traces</h1><p>Follow each run from original documents to human review.</p></div><Activity size={24} aria-hidden="true" /></div>
    {caseId && <div className="inline"><span className="muted">Filtered to one referral</span><Button variant="ghost" onClick={() => choose({ case_id: "", page: "1" })}>Show all runs</Button></div>}
    <div className="operations-layout">
      <section className="panel" aria-label="Processing runs">
        <div className="panel-body inline"><h2>Runs</h2><Button variant="ghost" size="icon" aria-label="Refresh runs" disabled={runs.isFetching} onClick={() => void runs.refetch()}><RefreshCw size={18} /></Button></div>
        {runs.isPending ? <p className="panel-body" role="status">Loading runs…</p> : runs.isError ? <div className="panel-body stack" role="alert"><p>{runs.error.message}</p><Button variant="secondary" onClick={() => void runs.refetch()}>Retry loading</Button></div> : !runs.data.items.length ? <div className="panel-body stack"><p>No runs recorded.</p><Link href="/referrals/new" className="button button--secondary">Upload a packet</Link></div> : <ul className="record-list">{runs.data.items.map((run) => <li key={run.id}><button className="record-select" aria-pressed={selected === run.id} onClick={() => choose({ run_id: run.id })}><span className="record-title">{run.configuration} / revision {run.input_revision}</span><span className="text-small muted">{run.id.slice(0, 8)} / {new Date(run.created_at).toLocaleString()}</span><span className="badge">{run.status}</span></button></li>)}</ul>}
        {runs.data && <div className="panel-body inline"><Button variant="secondary" disabled={page === 1} onClick={() => choose({ page: String(page - 1) })}>Previous</Button><span className="text-small">Page {page}</span><Button variant="secondary" disabled={page * pageSize >= runs.data.total} onClick={() => choose({ page: String(page + 1) })}>Next</Button></div>}
      </section>
      {selected ? <RunTrace key={selected} id={selected} /> : <section className="panel state-panel"><Activity size={28} aria-hidden="true" /><h2>Select a processing run</h2><p>Inspect actual node attempts, measured durations, input versions and recorded errors.</p></section>}
    </div>
  </>;
}

function RunTrace({ id }: { id: string }) {
  const cache = useQueryClient();
  const trace = useQuery({ queryKey: ["run", id], queryFn: ({ signal }) => api<RunDetail>(`/api/runs/${encodeURIComponent(id)}`, { signal }), refetchInterval: (q) => q.state.data && ["queued", "running"].includes(q.state.data.run.status) ? 2000 : false });
  const caseId = trace.data?.run.case_id;
  const referral = useQuery({ queryKey: ["case", caseId], queryFn: ({ signal }) => api<CaseDetail>(`/api/cases/${encodeURIComponent(caseId!)}`, { signal }), enabled: Boolean(caseId) });
  const retry = useMutation({ mutationFn: () => api<RunDetail>(`/api/runs/${encodeURIComponent(id)}/retry`, { method: "POST", body: JSON.stringify({ expected_revision: referral.data?.case.revision }) }), onSuccess: (value) => { cache.setQueryData(["run", id], value); void cache.invalidateQueries({ queryKey: ["runs"] }); void cache.invalidateQueries({ queryKey: ["cases"] }); void cache.invalidateQueries({ queryKey: ["case", caseId] }); } });
  if (trace.isPending) return <div className="panel panel-body" role="status">Loading node attempts…</div>;
  if (trace.isError) return <div className="panel panel-body stack" role="alert"><p>{trace.error.message}</p><Button variant="secondary" onClick={() => void trace.refetch()}>Retry loading</Button></div>;
  const { run, job, nodes, measured_node_ms } = trace.data;
  const current = referral.data?.case.current_run_id === id && referral.data.case.revision === run.input_revision;
  return <section className="panel panel-body stack" aria-label="Selected run details">
    <div className="inline"><h2>Run {id.slice(0, 8)}</h2><span className="badge">{run.status}</span><Link className="button button--secondary" href={`/referrals/${run.case_id}?run_id=${run.id}`}>Open referral</Link></div>
    <dl className="metadata-grid"><div><dt>Configuration</dt><dd>{run.configuration}</dd></div><div><dt>Measured node time</dt><dd>{measured_node_ms === null ? "Not measured" : `${measured_node_ms.toLocaleString()} ms`}</dd></div><div><dt>Input revision</dt><dd>{run.input_revision}</dd></div><div><dt>Configuration hash</dt><dd className="break-text">{run.config_hash}</dd></div></dl>
    {job?.error && <div className="inline-alert" role="alert"><p><strong>{job.error_category}</strong><br />{job.error}</p></div>}
    {job?.status === "failed" && <div className="stack"><p className="text-small muted">Retry resumes saved nodes with the same original versions. Changed evidence requires a new run.</p><Button disabled={!current || retry.isPending} onClick={() => retry.mutate()}>{retry.isPending ? "Queueing retry…" : "Retry failed run"}</Button>{!current && <p className="text-small">This run is not the current input revision. Open the referral to reprocess.</p>}</div>}
    {retry.isError && <p role="alert" className="field-error">{retry.error.message} Refresh the referral before retrying a stale request.</p>}
    {retry.isSuccess && <p role="status">Retry queued. Completed node artifacts are preserved.</p>}
    {!nodes.length ? <p className="muted">No node attempts were recorded for this run. Imported CLI results do not imply measured workflow timing.</p> : <ol className="trace-nodes">{nodes.map((node) => <li key={node.id}><details><summary><span className="trace-name">{node.node.split(":")[0].replaceAll("_", " ")}</span><span className="badge">{node.status}</span><span className="text-small tabular">{node.duration_ms === null ? "Not measured" : `${node.duration_ms.toLocaleString()} ms`}</span></summary><div className="stack trace-detail"><p className="text-small muted">Attempt {node.attempt} / version {node.version}</p>{node.error && <p role="alert" className="field-error">{node.error}</p>}<h3>Inputs</h3><pre className="json-data">{JSON.stringify(node.inputs, null, 2)}</pre><h3>Outputs</h3><pre className="json-data">{node.outputs ? JSON.stringify(node.outputs, null, 2) : "No completed output"}</pre></div></details></li>)}</ol>}
  </section>;
}
