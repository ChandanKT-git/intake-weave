"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FlaskConical, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api, type HealthResponse } from "@/lib/api";
import type { components } from "@/lib/api-types";
import { caseLinks, configurationNames, coreMetrics, metricDisplay, parseEvaluationReport, valueAt, type ConfigurationName, type EvaluationCase, type EvaluationReport } from "@/lib/evaluation-report";
import "@/styles/operations.css";
import "@/styles/evaluations.css";

type EvaluationDetail = components["schemas"]["EvaluationDetail"];
type EvaluationList = components["schemas"]["EvaluationList"];
type EvaluationRequest = components["schemas"]["EvaluationRequest"];
const active = (status: string) => status === "queued" || status === "running";
const pageSize = 10;

export function EvaluationExplorer() {
  const params = useSearchParams();
  const router = useRouter();
  const selected = params.get("evaluation_id");
  const invalidPin = params.getAll("evaluation_id").length > 1 || (params.has("evaluation_id") && !selected);
  const requestedPage = Number(params.get("page") || 1);
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 && Number.isSafeInteger(requestedPage * pageSize) ? requestedPage : 1;
  const detail = useRef<HTMLDivElement>(null);
  const evaluations = useQuery({
    queryKey: ["evaluations", page],
    queryFn: ({ signal }) => api<EvaluationList>(`/api/evaluations?limit=${pageSize}&offset=${(page - 1) * pageSize}`, { signal }),
    refetchInterval: (q) => q.state.status !== "error" && q.state.data?.items.some((item) => active(item.status)) ? 3000 : false,
  });
  useEffect(() => { if (selected || invalidPin) detail.current?.focus({ preventScroll: true }); }, [selected, invalidPin]);
  function choose(updates: Record<string, string>) {
    const next = new URLSearchParams(params.toString());
    Object.entries(updates).forEach(([key, value]) => value ? next.set(key, value) : next.delete(key));
    if (updates.evaluation_id) detail.current?.focus();
    router.push(`/evaluations?${next}`, { scroll: false });
  }
  return <div className="evaluation-explorer stack">
    <div className="page-header"><div><h1>Evaluations</h1><p>Compare recorded runs on frozen synthetic datasets.</p></div><FlaskConical size={24} aria-hidden="true" /></div>
    <EvaluationQueue onQueued={(id) => choose({ evaluation_id: id, page: "1" })} />
    <div className="operations-layout evaluation-layout">
      <section className="panel" aria-labelledby="evaluations-heading">
        <div className="panel-body inline"><h2 id="evaluations-heading">Saved evaluations</h2><Button variant="ghost" size="icon" aria-label="Refresh evaluations" disabled={evaluations.isFetching} onClick={() => void evaluations.refetch()}><RefreshCw size={18} aria-hidden="true" /></Button></div>
        {evaluations.isPending ? <div role="status" aria-label="Loading evaluations"><span className="sr-only">Loading evaluations…</span>{Array.from({ length: 3 }, (_, index) => <div key={index} className="panel-body stack" aria-hidden="true"><div className="skeleton skeleton--long" /><div className="skeleton skeleton--short" /><div className="skeleton" /></div>)}</div> : evaluations.isError ? <div className="panel-body stack" role="alert"><p>{evaluations.error.message}</p><Button variant="secondary" onClick={() => void evaluations.refetch()}>Retry loading evaluations</Button></div> : !evaluations.data.items.length ? <div className="panel-body stack"><p>{page === 1 ? "No evaluations recorded." : "No evaluations on this page."}</p><p className="text-small muted">Queue an explicit dataset, split, and configuration above. No sample reports are assumed.</p></div> : <ul className="record-list">{evaluations.data.items.map((item) => <li key={item.id}><button className="record-select" aria-pressed={!invalidPin && selected === item.id} onClick={() => choose({ evaluation_id: item.id })}><span className="record-title">{item.dataset} / {item.split}</span><span className="text-small">{item.configurations.join(" + ")}</span><span className="text-small muted">{new Date(item.created_at).toLocaleString()} / {item.id.slice(0, 8)}</span><span className="badge">{item.status}</span><span className="text-small">{item.progress.terminal} terminal / {item.total} planned runs</span></button></li>)}</ul>}
        {(page > 1 || Boolean(evaluations.data?.total)) && <nav className="panel-body inline" aria-label="Evaluation pages"><Button variant="secondary" disabled={page === 1 || evaluations.isFetching} onClick={() => choose({ page: String(page - 1) })}>Previous</Button><span className="text-small">Page {page}{evaluations.data ? ` / ${evaluations.data.total} saved` : ""}</span><Button variant="secondary" disabled={!evaluations.data || evaluations.isFetching || evaluations.isError || page * pageSize >= evaluations.data.total} onClick={() => choose({ page: String(page + 1) })}>Next</Button></nav>}
      </section>
      <div ref={detail} tabIndex={-1} className="evaluation-selection" role="region" aria-label="Selected evaluation">
        {invalidPin ? <section className="panel panel-body stack" role="alert"><h2>Invalid evaluation link</h2><p>Select one evaluation from the list. No report has been substituted.</p></section> : selected ? <EvaluationResult key={selected} id={selected} /> : evaluations.data?.total === 0 ? null : <section className="panel state-panel"><FlaskConical size={28} aria-hidden="true" /><h2>Select an evaluation</h2><p>Inspect recorded metrics, denominators, configuration snapshots, and individual run failures.</p></section>}
      </div>
    </div>
  </div>;
}

function EvaluationQueue({ onQueued }: { onQueued: (id: string) => void }) {
  const cache = useQueryClient();
  const health = useQuery({ queryKey: ["health"], queryFn: ({ signal }) => api<HealthResponse>("/api/health", { signal }) });
  const [dataset, setDataset] = useState<EvaluationRequest["dataset"]>("smoke-v1");
  const [split, setSplit] = useState<EvaluationRequest["split"]>("dev");
  const [choices, setChoices] = useState<ConfigurationName[]>(["baseline", "improved"]);
  const [problem, setProblem] = useState<string | null>(null);
  const configGroup = useRef<HTMLFieldSetElement>(null);
  const errorFocus = useRef<HTMLDivElement>(null);
  const available = (name: ConfigurationName) => !health.isError && health.data?.configurations[name] === "available";
  // Retain explicit user choices while excluding configurations the health API cannot confirm.
  const configurations = choices.filter(available);
  const queue = useMutation({
    mutationFn: async (request: EvaluationRequest) => {
      const result = await api<EvaluationDetail>("/api/evaluations", { method: "POST", body: JSON.stringify(request) });
      if (!result?.id || !["queued", "running", "completed", "failed"].includes(result.status) || result.dataset !== request.dataset || result.split !== request.split || !Array.isArray(result.configurations) || result.configurations.length !== request.configurations.length || request.configurations.some((name) => !result.configurations.includes(name))) throw new Error("The API did not confirm the requested evaluation. Refresh saved evaluations before retrying; it may have been queued.");
      return result;
    },
    onSuccess: (result) => { cache.setQueryData(["evaluation", result.id], result); void cache.invalidateQueries({ queryKey: ["evaluations"] }); onQueued(result.id); },
  });
  useEffect(() => { if (queue.isError) errorFocus.current?.focus(); }, [queue.isError]);
  return <section className="panel panel-body stack" aria-labelledby="queue-evaluation-heading">
    <div><h2 id="queue-evaluation-heading">Queue an evaluation</h2><p className="text-small muted">Local, synthetic administrative testing only. “Improved” is a configuration name, not a claim of better performance.</p></div>
    <form className="stack" noValidate aria-busy={queue.isPending} onSubmit={(event) => {
      event.preventDefault();
      if (queue.isPending) return;
      if (!configurations.length) { setProblem("Select at least one configuration confirmed available by the health API."); configGroup.current?.focus(); return; }
      setProblem(null); queue.mutate({ dataset, split, configurations });
    }}>
      <div className="evaluation-form-grid">
        <div className="field-group"><label htmlFor="evaluation-dataset">Dataset</label><select id="evaluation-dataset" className="field" value={dataset} disabled={queue.isPending} onChange={(event) => { const value = event.target.value; if (value === "smoke-v1" || value === "benchmark-v1") setDataset(value); }}><option value="smoke-v1">smoke-v1</option><option value="benchmark-v1">benchmark-v1</option></select></div>
        <div className="field-group"><label htmlFor="evaluation-split">Split</label><select id="evaluation-split" className="field" value={split} disabled={queue.isPending} aria-describedby="evaluation-held-out" onChange={(event) => { const value = event.target.value; if (value === "train" || value === "dev" || value === "test") setSplit(value); }}><option value="train">Train</option><option value="dev">Dev</option><option value="test">Test / held-out</option></select></div>
        <fieldset ref={configGroup} tabIndex={-1} className="field-group evaluation-configurations" aria-describedby={`evaluation-availability${problem ? " evaluation-config-error" : ""}`}><legend>Configurations</legend><div className="inline">{configurationNames.map((name) => <label className="evaluation-check" key={name}><input type="checkbox" checked={configurations.includes(name)} disabled={queue.isPending || !available(name)} onChange={(event) => { setChoices((current) => event.target.checked ? [...current.filter((item) => item !== name), name] : current.filter((item) => item !== name)); setProblem(null); }} /><span>{name}<small className="muted">{health.isPending ? "Checking availability…" : health.isError ? "Availability unknown" : health.data?.configurations[name] || "Not available"}</small></span></label>)}</div></fieldset>
      </div>
      <div id="evaluation-availability" className="inline text-small muted"><span>Only configurations reported “available” can be queued.</span><Button variant="ghost" disabled={health.isFetching || queue.isPending} onClick={() => void health.refetch()}>{health.isFetching ? "Checking availability…" : "Refresh availability"}</Button></div>
      {health.isError && <p role="alert" className="field-error">{health.error.message} Retry with Refresh availability.</p>}
      {problem && <p id="evaluation-config-error" className="field-error" role="alert">{problem}</p>}
      <div id="evaluation-held-out" className="inline-alert"><p><strong>{split === "test" ? "Held-out test selected." : "Keep test held out."}</strong> Tune on train/dev; freeze configuration choices before inspecting test results. Repeated test inspection can invalidate held-out claims. This interface does not enforce a tuning freeze. The report records the manifest hash and per-run configuration/policy snapshots, not proof of an untouched test set.</p></div>
      <p className="text-small muted">The worker creates separate runtime referrals. Active policies must exactly match the dataset manifest; use a dedicated evaluation database. Evaluations do not import or replace policies. Only one evaluation can be active at a time.</p>
      {queue.isError && <div ref={errorFocus} tabIndex={-1} className="inline-alert" role="alert"><div><strong>Queueing not confirmed.</strong><p>{queue.error.message}</p><p>Your selections are retained. Refresh saved evaluations before retrying an interrupted request to avoid a duplicate.</p></div></div>}
      {queue.isSuccess && <p role="status">API accepted evaluation {queue.data.id}. Its persisted status is shown below; acceptance does not mean completion.</p>}
      <div><Button type="submit" disabled={queue.isPending || health.isPending || health.isError} aria-busy={queue.isPending}>{queue.isPending ? "Queueing evaluation…" : "Queue evaluation"}</Button></div>
    </form>
  </section>;
}

function EvaluationResult({ id }: { id: string }) {
  const evaluation = useQuery({
    queryKey: ["evaluation", id], queryFn: ({ signal }) => api<EvaluationDetail>(`/api/evaluations/${encodeURIComponent(id)}`, { signal }),
    refetchInterval: (q) => q.state.status !== "error" && q.state.data && active(q.state.data.status) ? 2000 : false,
  });
  const download = useMutation({ mutationFn: async () => {
    const result = await api<EvaluationDetail>(`/api/evaluations/${encodeURIComponent(id)}/export`);
    if (result?.id !== id) throw new Error("Export identity does not match the selected evaluation.");
    const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = `evaluation-${id}.json`; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } });
  if (evaluation.isPending) return <section className="panel panel-body stack" role="status" aria-label="Loading selected evaluation"><span className="sr-only">Loading selected evaluation…</span><div className="skeleton skeleton--short" aria-hidden="true" /><div className="metadata-grid" aria-hidden="true">{Array.from({ length: 4 }, (_, index) => <div key={index} className="panel-body stack"><div className="skeleton skeleton--short" /><div className="skeleton" /></div>)}</div><div aria-hidden="true">{Array.from({ length: 6 }, (_, index) => <div key={index} className="skeleton-line"><div className="skeleton" /><div className="skeleton" /><div className="skeleton" /></div>)}</div></section>;
  if (evaluation.isError) return <section className="panel panel-body stack" role="alert"><h2>Evaluation unavailable</h2><p>{evaluation.error.message}</p><p>No other evaluation has been substituted. Automatic polling is paused.</p><Button variant="secondary" onClick={() => void evaluation.refetch()}>Retry loading evaluation</Button></section>;
  const item = evaluation.data;
  if (item.id !== id) return <section className="panel panel-body stack" role="alert"><p>The response does not match the selected evaluation. No report is shown.</p><Button variant="secondary" onClick={() => void evaluation.refetch()}>Retry loading evaluation</Button></section>;
  const parsed = item.report === null ? null : parseEvaluationReport(item.report);
  const report = parsed?.success ? parsed.data : null;
  const matches = report && report.evaluation_id === id && report.dataset === item.dataset && report.dataset_hash === item.dataset_hash && report.split === item.split && report.total_runs === item.total && configurationNames.every((name) => Boolean(report.configurations[name]) === item.configurations.includes(name));
  return <section className="panel panel-body stack" aria-labelledby="evaluation-detail-heading">
    <div className="inline"><h2 id="evaluation-detail-heading">{item.dataset} / {item.split}</h2><span className="badge">{item.status}</span><Button variant="ghost" size="icon" aria-label="Refresh selected evaluation" disabled={evaluation.isFetching} onClick={() => void evaluation.refetch()}><RefreshCw size={18} aria-hidden="true" /></Button><Button variant="secondary" disabled={download.isPending} onClick={() => download.mutate()}>{download.isPending ? "Exporting…" : "Export JSON"}</Button></div>
    {download.isError && <p role="alert" className="field-error">{download.error.message} Retry with Export JSON.</p>}
    {download.isSuccess && <p role="status" className="text-small">JSON export prepared. Check your browser downloads.</p>}
    <dl className="metadata-grid text-small"><div><dt>Evaluation ID</dt><dd className="break-text">{item.id}</dd></div><div><dt>Configurations</dt><dd>{item.configurations.join(" + ")}</dd></div><div><dt>Queued at</dt><dd>{new Date(item.created_at).toLocaleString()}</dd></div><div><dt>Completed at</dt><dd>{item.completed_at ? new Date(item.completed_at).toLocaleString() : "Not completed"}</dd></div><div className="evaluation-full-width"><dt>Frozen manifest SHA-256</dt><dd className="break-text">{item.dataset_hash}</dd></div></dl>
    <section className="stack evaluation-divider" aria-labelledby="evaluation-progress-heading"><h3 id="evaluation-progress-heading">Persisted run counts</h3><dl className="evaluation-counts tabular"><div><dt>Planned</dt><dd>{item.total}</dd></div>{Object.entries(item.progress).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl><p className="text-small muted" role="status">{active(item.status) ? "This active evaluation refreshes automatically. Counts reflect saved mappings and runs, not estimated progress." : "Evaluation is terminal; automatic polling has stopped."}</p></section>
    {item.error && <div className="inline-alert" role="alert"><p><strong>Evaluation error</strong><br />{item.error}</p></div>}
    {item.report === null ? <p className="muted">{active(item.status) ? "The final report is not available yet. No metrics are inferred from progress counts." : "No final report was saved. Review the recorded error or queue a new evaluation after resolving it."}</p> : !report || !matches ? <div className="inline-alert" role="alert"><p>The report has an unsupported, incomplete, or mismatched structure. No comparison values are shown. Retry using Refresh selected evaluation, or export the original JSON for inspection.</p></div> : <ReportContent report={report} />}
  </section>;
}

function MetricCell({ metrics, path, unit }: { metrics: unknown; path: string; unit?: "ms" | "count" }) {
  const display = metricDisplay(valueAt(metrics, path), unit);
  return <><strong className="tabular">{display.value}</strong><span className="evaluation-metric-detail muted">{display.detail}</span></>;
}

function RecordedCount({ value }: { value: unknown }) {
  return <>{typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString() : "N/A / not recorded"}</>;
}

function ReportContent({ report }: { report: EvaluationReport }) {
  const names = configurationNames.filter((name) => report.configurations[name]);
  return <>
    <section className="stack evaluation-divider" aria-labelledby="evaluation-comparison-heading"><h3 id="evaluation-comparison-heading">Configuration comparison</h3><p className="text-small muted">{report.case_count} authoring cases / {report.total_runs} runtime runs. Rates use the actual denominators below; N/A is not zero. No configuration is designated a winner.</p>
      <table className="evaluation-table"><caption className="sr-only">Core metrics by configuration, with recorded denominators and measurement gaps</caption><thead><tr><th scope="col">Metric</th>{configurationNames.map((name) => <th scope="col" key={name}>{name}</th>)}</tr></thead><tbody>{coreMetrics.map((metric) => <tr key={metric.path}><th scope="row">{metric.label}</th>{configurationNames.map((name) => <td data-label={name} key={name}>{report.configurations[name] ? <MetricCell metrics={report.configurations[name]!.metrics} path={metric.path} unit={metric.unit} /> : <span className="muted">Not selected / no run</span>}</td>)}</tr>)}</tbody></table>
      {names.map((name) => { const metrics = report.configurations[name]!.metrics; return <div className="text-small stack" key={name}><h4>{name} / abstentions & retrieval scope</h4><dl className="metadata-grid">{[["Field abstentions", "fields.abstentions"], ["Expected field abstentions", "fields.expected_abstentions"], ["Document abstentions", "document_classification.abstentions"], ["Page abstentions", "page_classification.abstentions"], ["Unverified evidence predictions", "evidence.unverified_predictions"], ["Retrieval K", "retrieval.k"]].map(([label, path]) => <div key={path}><dt>{label}</dt><dd><RecordedCount value={valueAt(metrics, path)} /></dd></div>)}</dl></div>; })}
    </section>
    <section className="stack evaluation-divider" aria-labelledby="evaluation-freeze-heading"><h3 id="evaluation-freeze-heading">Freeze metadata & methodology</h3><dl className="metadata-grid text-small"><div><dt>Report schema</dt><dd>{report.schema_version}</dd></div><div><dt>Selected split</dt><dd>{report.split}</dd></div><div className="evaluation-full-width"><dt>Manifest hash scope</dt><dd>{report.hash_scope}</dd></div><div className="evaluation-full-width"><dt>Dataset inventory hash</dt><dd className="break-text">{report.inventory_hash}</dd></div></dl>
      <p className="text-small muted">Snapshots establish what ran, not whether test results influenced tuning. Measured latency excludes some workflow time; consult the raw latency scope below. Human outcomes and monetary cost are not inferred.</p>
      {names.map((name) => { const config = report.configurations[name]!; const snapshots = Array.from(new Map(config.cases.map((row) => [row.config_hash, row.configuration_snapshot])).entries()); return <details key={name}><summary>{name} / configuration versions, hashes & raw methodology</summary><div className="stack">{snapshots.length ? snapshots.map(([hash, snapshot]) => <div key={hash} className="stack"><p className="text-small break-text"><strong>Configuration hash</strong> {hash}</p><pre className="json-data">{JSON.stringify(snapshot, null, 2)}</pre></div>) : <p>No per-run configuration snapshots recorded.</p>}<h4>Methodology (as reported)</h4><pre className="json-data">{JSON.stringify(config.methodology, null, 2)}</pre><details><summary>All raw metric counts and class breakdowns</summary><pre className="json-data">{JSON.stringify(config.metrics, null, 2)}</pre></details></div></details>; })}
    </section>
    <section className="stack evaluation-divider" aria-labelledby="evaluation-differences-heading"><h3 id="evaluation-differences-heading">Per-case differences</h3><p className="text-small muted">Raw baseline-to-improved changes are descriptive, not a direction-of-quality judgment. Run metadata and measured durations are recorded separately.</p>
      {!report.comparisons.length ? <p>No paired comparisons were recorded{names.length < 2 ? "; only one configuration was selected" : ""}.</p> : report.comparisons.map((comparison) => <details key={comparison.case_key}><summary><span>{comparison.case_key}</span><span className="muted">{comparison.differences.length} differences</span></summary><div className="stack">{names.map((name) => { const row = report.configurations[name]!.cases.find((candidate) => candidate.case_key === comparison.case_key); return row ? <CaseRun key={name} row={row} /> : null; })}{!comparison.differences.length ? <p>No scoring differences recorded.</p> : <table className="evaluation-table"><caption className="sr-only">Scoring differences for {comparison.case_key}</caption><thead><tr><th scope="col">Metric</th><th scope="col">baseline</th><th scope="col">improved</th></tr></thead><tbody>{comparison.differences.map((difference, index) => <tr key={`${difference.metric}:${index}`}><th scope="row">{difference.metric}{difference.delta !== undefined && <span className="evaluation-metric-detail muted">Delta (raw): {difference.delta}</span>}</th><td data-label="baseline"><code>{JSON.stringify(difference.baseline)}</code></td><td data-label="improved"><code>{JSON.stringify(difference.improved)}</code></td></tr>)}</tbody></table>}</div></details>)}
    </section>
    <section className="stack evaluation-divider" aria-labelledby="evaluation-failures-heading"><h3 id="evaluation-failures-heading">Failures & individual runs</h3>{names.map((name) => { const config = report.configurations[name]!; return <div key={name} className="stack"><h4>{name}</h4><p className="text-small muted">Attempt telemetry: {config.failures.measured_cases} measured cases / {config.failures.unmeasured_cases} unmeasured cases. Failed attempts can belong to a subsequently completed run.</p>{!config.failures.attempts.length ? <p className="text-small">No failure attempts recorded{config.failures.unmeasured_cases ? "; telemetry is incomplete" : ""}.</p> : <ul className="evaluation-failures">{config.failures.attempts.map((failure, index) => { const row = config.cases.find((candidate) => candidate.case_id === failure.case_id); return <li key={`${failure.case_id}:${index}`} className="stack"><p><strong>{failure.category} / {failure.node} / attempt {failure.attempt}</strong></p><p className="break-text">{failure.message}</p>{row ? <CaseRun row={row} /> : <p className="text-small">Authoring case: {failure.case_id}. No runtime link recorded.</p>}</li>; })}</ul>}<details><summary>All {name} case runs ({config.cases.length})</summary><div className="stack">{config.cases.map((row) => <div key={row.case_key} className="stack evaluation-case"><CaseRun row={row} /><details><summary>Raw case scores, attempts & frozen policy snapshot</summary><pre className="json-data">{JSON.stringify(row, null, 2)}</pre></details></div>)}</div></details></div>; })}</section>
  </>;
}

function CaseRun({ row }: { row: EvaluationCase }) {
  const links = caseLinks(row);
  return <div className="evaluation-case-run stack"><div className="inline"><strong className="break-text">{row.case_key} / {row.configuration}</strong><span className="badge">{row.run_status}</span>{row.failed && <span className="badge">Scored as failed</span>}</div><p className="text-small muted">Measured latency: {row.latency_ms === null ? "N/A / not measured" : `${row.latency_ms.toLocaleString()} ms`} / Retries: {row.retry_count === null ? "N/A / not measured" : row.retry_count}</p><p className="text-small muted">{row.latency_scope}</p><div className="inline"><Link className="button button--secondary" href={links.referral} aria-label={`Open ${row.case_key} ${row.configuration} referral`}>Open referral</Link><Link className="button button--secondary" href={links.trace} aria-label={`Open ${row.case_key} ${row.configuration} trace`}>Open trace</Link></div></div>;
}
