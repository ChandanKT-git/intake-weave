"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { ArrowLeft, FileText, RefreshCw } from "lucide-react";
import { api, ApiError, type HealthResponse } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/ui/status-badge";
import { EvidencePanel } from "@/components/evidence-panel";
import { PolicyRequirements } from "@/components/policy-requirements";
import { CorrectionForm, FindingReview, ObservationSources, rationaleSchema } from "@/components/finding-review";
import { fieldLabel, safeReturnTo, selectEvidence, type CaseDetail, type Observation, type ReviewAction, type SaveAction } from "@/lib/workbench-evidence";

const tabs = ["fields", "findings", "requirements", "notes", "audit"] as const;
const noteSchema = z.object({ text: z.string().trim().min(1, "Write a note before saving.").max(4000, "Use no more than 4,000 characters.") });
const dateTime = (value: string) => new Date(value.endsWith("Z") || /[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`).toLocaleString();

export function CaseWorkspace({ id }: { id: string }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const client = useQueryClient();
  const runParam = params.get("run_id");
  const mobilePane = params.get("pane") === "review" ? "review" : params.get("pane") === "evidence" || params.has("version") ? "evidence" : "review";
  const evidenceOrigin = useRef<HTMLElement | null>(null);
  const focusPane = useRef<"review" | "evidence" | null>(null);
  const urlState = params.toString();
  useEffect(() => {
    const pane = focusPane.current;
    if (!pane) return;
    focusPane.current = null;
    if (!window.matchMedia("(max-width: 48rem)").matches) {
      const evidence = document.querySelector(".wb-evidence");
      if (pane === "evidence" && evidence) evidence.scrollTop = 0;
      return;
    }
    const target = pane === "review" && evidenceOrigin.current?.isConnected ? evidenceOrigin.current : document.getElementById(`${pane}-heading`);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "start", behavior: "instant" });
  }, [urlState]);
  const [notice, setNotice] = useState("");
  const base = `/api/cases/${encodeURIComponent(id)}`;
  const queryKey = ["case", id, runParam || "current"];
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => api<CaseDetail>(`${base}${runParam ? `?run_id=${encodeURIComponent(runParam)}` : ""}`, { signal }),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => !query.state.data?.historical && ["queued", "running"].includes(query.state.data?.job?.status ?? "") ? 1500 : false,
  });
  // In-page selection replaces the entry so one Back press returns to the queue.
  function updateUrl(values: Record<string, string | null>) {
    const next = new URLSearchParams(params.toString());
    Object.entries(values).forEach(([key, value]) => value === null ? next.delete(key) : next.set(key, value));
    router.replace(`${pathname}${next.size ? `?${next}` : ""}`, { scroll: false });
  }
  const mutation = useMutation({
    mutationFn: async (action: ReviewAction) => {
      if (!query.data || query.data.historical || query.data.evaluation_id) throw new Error("Historical and evaluation evidence is read-only. Upload a separate packet to review it.");
      const revision = query.data.case.revision;
      let body: string | FormData;
      if (action.values instanceof FormData) {
        body = action.values;
        body.set("expected_revision", String(revision));
      } else body = JSON.stringify({ ...action.values, expected_revision: revision });
      return api<CaseDetail>(`${base}/${action.endpoint}`, { method: "POST", body });
    },
    onMutate: () => setNotice(""),
    onSuccess: (detail, action) => {
      const currentRun = detail.case.current_run_id;
      client.setQueriesData<CaseDetail>({ queryKey: ["case", id] }, (cached) => {
        const cachedRun = cached?.result?.run_id ?? cached?.job?.run_id;
        return cached && cachedRun && cachedRun !== currentRun ? { ...cached, historical: true, case: detail.case, readiness: { ...cached.readiness, can_approve: false, blockers: ["Historical evidence is read-only. Return to the current run to review."], policy_validation: "historical" } } : cached;
      });
      client.setQueryData(["case", id, "current"], detail);
      if (detail.result?.run_id === runParam || detail.job?.run_id === runParam) client.setQueryData(queryKey, detail);
      if (action.endpoint === "reprocess" || action.endpoint === "documents") {
        updateUrl({ run_id: null, version: null, page: null, observation: null });
      }
      void client.invalidateQueries({ queryKey: ["cases"] });
      setNotice(action.endpoint === "documents" ? "Documents accepted. Baseline processing queued; prior approval invalidated." : action.endpoint === "reprocess" ? "Reprocessing queued. Prior approval invalidated." : action.endpoint === "approve" ? "Approval saved for this revision." : "Review change saved.");
    },
  });
  const save: SaveAction = async (action) => {
    if (mutation.isPending || query.isFetching || query.data?.historical || query.data?.evaluation_id) return false;
    try { await mutation.mutateAsync(action); return true; } catch { return false; }
  };
  const returnTo = safeReturnTo(params.get("returnTo"));
  if (!query.data) return <div className="workbench stack" data-mobile-pane={mobilePane}><Link className="button button--ghost wb-back" href={returnTo}><ArrowLeft size={16} aria-hidden="true" />Back to referrals</Link>{query.isError ? <div className="panel state-panel"><h1>Referral unavailable</h1><p role="alert">{query.error.message}</p><div className="inline"><Button onClick={() => void query.refetch()}>Retry referral</Button>{runParam && <Button variant="secondary" onClick={() => updateUrl({ run_id: null, version: null, page: null, observation: null })}>Open current run</Button>}</div></div> : <div className="stack" role="status" aria-label="Loading referral"><h1>Loading referral</h1><span className="sr-only">Retrieving documents and review history…</span><div className="wb-readiness" aria-hidden="true"><div className="skeleton" /><div className="skeleton" /></div><div className="wb-grid" aria-hidden="true">{["wb-inventory", "wb-evidence", "wb-review"].map((pane) => <div key={pane} className={`${pane} panel wb-loading-pane`}><div className="wb-pane-heading"><div className="skeleton skeleton--long" /></div><div className="wb-pane-body stack">{Array.from({ length: 6 }, (_, index) => <div key={index} className="wb-loading-row stack"><div className="skeleton skeleton--long" /><div className="skeleton skeleton--short" /></div>)}</div></div>)}</div></div>}</div>;
  const detail = query.data;
  const selection = selectEvidence(detail, params);
  const runId = detail.result?.run_id ?? detail.job?.run_id ?? detail.case.current_run_id ?? "";
  const processing = !detail.historical && ["queued", "running"].includes(detail.job?.status ?? "");
  const disabled = detail.historical || Boolean(detail.evaluation_id) || mutation.isPending || query.isFetching || processing;
  const tab = tabs.find((value) => value === params.get("tab")) ?? "fields";
  function selectSource(version: string, page: number, observation?: Observation) {
    if (!runId) return;
    client.setQueryData(["case", id, runId], detail);
    if (document.activeElement instanceof HTMLElement && document.activeElement.closest(".wb-review")) evidenceOrigin.current = document.activeElement;
    focusPane.current = "evidence";
    updateUrl({ run_id: runId, version, page: String(page), observation: observation?.id ?? null, pane: "evidence" });
  }
  const selectObservation = (observation: Observation) => selectSource(observation.evidence.document_version_id, observation.evidence.page_number, observation);
  function switchPane(pane: "review" | "evidence") {
    focusPane.current = pane;
    updateUrl({ pane });
  }
  return <div className="workbench stack" data-mobile-pane={mobilePane}>
    <Link className="button button--ghost wb-back" href={returnTo}><ArrowLeft size={16} aria-hidden="true" />Back to referrals</Link>
    <header className="wb-case-header"><div><div className="inline"><p className="wb-eyebrow">{detail.case.reference} / Revision {detail.case.revision}</p><StatusBadge status={detail.case.status} /></div><h1>{detail.case.patient_name ?? "Patient not yet verified"}</h1><p className="muted">{detail.case.service ?? "Service not yet verified"} / {detail.documents.length} documents / Local operator review</p></div><Button variant="secondary" disabled={query.isFetching || mutation.isPending} onClick={() => void query.refetch()}><RefreshCw size={16} aria-hidden="true" />{query.isFetching ? "Refreshing…" : "Refresh referral"}</Button></header>
    {detail.evaluation_id && <div className="inline-alert"><div><strong>Evaluation evidence: read-only</strong><p>This packet belongs to a frozen benchmark and does not count toward the operational queue.</p><Link className="button button--secondary" href={`/evaluations?evaluation_id=${encodeURIComponent(detail.evaluation_id)}`}>Open evaluation</Link></div></div>}
    {detail.historical && <div className="inline-alert"><div><strong>Historical evidence: read-only</strong><p>The header shows the current case. Documents and extraction below are pinned to run {runId}. Notes, audit and approvals are case-wide history.</p></div><Button variant="secondary" onClick={() => updateUrl({ run_id: null, version: null, page: null, observation: null })}>Return to current run</Button></div>}
    {query.isError && <div className="inline-alert" role="alert"><p>Refresh failed. Previously loaded data remains visible. {query.error.message}</p><Button variant="secondary" onClick={() => void query.refetch()}>Retry refresh</Button></div>}
    {mutation.isError && <div className="inline-alert" role="alert"><div><strong>Change was not confirmed.</strong><p>{mutation.error.message}</p><p>{mutation.error instanceof ApiError && mutation.error.status === 409 ? "Refresh the referral, compare the current evidence, then submit again. Your form input is retained." : "Your form input is retained. If the connection was interrupted, refresh and check the audit before retrying."}</p></div><Button variant="secondary" disabled={query.isFetching} onClick={() => void query.refetch()}>Refresh before retry</Button></div>}
    <div role="status" aria-live="polite" className="wb-announcement">{notice || (processing ? `Processing: ${fieldLabel(detail.job?.stage ?? "queued")}. Attempt ${detail.job?.attempt ?? 0} of ${detail.job?.max_attempts ?? 0}. Updates automatically while processing.` : "")}</div>
    {detail.job?.error && <div className="inline-alert" role="alert"><div><strong>{fieldLabel(detail.job.error_category ?? "Processing error")}</strong><p>{detail.job.error}</p><p>Review the source documents, then use Reprocess below to start a new run.</p></div></div>}
    <div className="wb-readiness"><div><strong>{detail.readiness.can_approve ? "Ready for a human approval decision" : `${detail.readiness.blockers.length} approval blocker${detail.readiness.blockers.length === 1 ? "" : "s"}`}</strong><p className="field-help">{detail.readiness.verified_field_count} verified fields / Policy validation: {detail.readiness.policy_validation}</p></div><details className="wb-disclosure" open><summary>Approval readiness</summary>{detail.readiness.blockers.length ? <ul>{detail.readiness.blockers.map((blocker) => <li key={blocker}>{blocker}</li>)}</ul> : <p>No blockers reported by the server. Explicit human approval is still required.</p>}</details></div>
    <div className="wb-mobile-switch" aria-label="Workbench pane"><Button variant="secondary" className="wb-pane-tab" aria-pressed={mobilePane === "review"} onClick={() => switchPane("review")}>Review</Button><Button variant="secondary" className="wb-pane-tab" aria-pressed={mobilePane === "evidence"} onClick={() => switchPane("evidence")}>Evidence</Button></div>
    <div className="wb-grid">
      <aside className="wb-inventory panel" aria-labelledby="inventory-heading"><div className="wb-pane-heading"><div><h2 id="inventory-heading">Documents</h2></div><span className="badge">{detail.documents.length}</span></div><div className="wb-inventory-list">{detail.documents.length ? detail.documents.map((document) => {
        const result = detail.result?.documents.find((item) => item.version_id === document.version_id);
        return <button key={document.version_id} className="wb-document" aria-pressed={selection.document?.version_id === document.version_id} onClick={() => selectSource(document.version_id, 1)}><FileText size={19} aria-hidden="true" /><span><strong>{document.name}</strong><span className="field-help">Version {document.version} / {result ? `${result.pages.length} pages` : "Not yet parsed"}</span><span className="field-help">{Math.ceil(document.byte_size / 1024)} KB{result?.pages.some((page) => page.quality !== "readable") ? " / Needs inspection" : ""}</span></span></button>;
      }) : <p className="wb-pane-body muted">No documents in this run.</p>}</div></aside>
      <EvidencePanel detail={detail} selection={selection} runId={runId} onSelect={selectSource} onReturn={() => switchPane("review")} />
      <section className="wb-review panel" aria-labelledby="review-heading"><div className="wb-pane-heading"><div><h2 id="review-heading" tabIndex={-1}>Review the evidence</h2></div></div>
        <nav className="wb-tabs" aria-label="Case sections">{tabs.map((value) => <button key={value} type="button" aria-current={tab === value ? "page" : undefined} onClick={() => updateUrl({ tab: value })}>{fieldLabel(value)}{value === "findings" && detail.result ? ` (${detail.result.findings.length})` : ""}</button>)}</nav>
        <div className="wb-pane-body">
          <a className="button button--ghost" href="#human-approval">Go to approval review</a>
          {!detail.result && <div className="wb-empty"><h3>{processing ? "Extraction in progress" : "No extraction result"}</h3><p>{processing ? "Inspect originals while the worker processes this packet. Fields and findings appear only after processing completes." : "No fields or findings have been published for this run. Inspect the documents and reprocess when ready."}</p></div>}
          <section hidden={tab !== "fields"} aria-label="Extracted fields" className="stack">
            {detail.result?.summary && <p className="wb-summary">{detail.result.summary}</p>}
            {detail.result && !detail.result.fields.length && <p className="muted">No fields were extracted. Nothing has been inferred.</p>}
            {detail.result?.fields.map((field) => {
              const observations = detail.result!.observations.filter((observation) => field.observation_ids.includes(observation.id));
              const correction = detail.corrections.filter((item) => item.field === field.field).at(-1);
              return <article key={field.field} className="wb-review-item stack" data-selected={observations.some((observation) => observation.id === selection.observation?.id)}><div className="inline"><h3>{fieldLabel(field.field)}</h3><span className="badge">{fieldLabel(field.state)}</span></div>{observations.length ? <button type="button" className="wb-field-value" onClick={() => selectObservation(observations.find((observation) => observation.normalized_value === field.value) ?? observations[0])}>{field.value ?? "Compare source values"}<span>Open evidence</span></button> : <p className="wb-field-value">{field.value ?? "No verified value"}</p>}<p className="field-help">{field.reason}</p>
                {correction && <div className="wb-correction-overlay"><strong>Reviewer overlay: {correction.value}</strong><span className="badge">{correction.verified ? "Source verified" : "Unverified assertion"}</span><p className="field-help">{correction.rationale} / Revision {correction.revision}</p></div>}
                {field.state === "matching" ? <details className="wb-disclosure"><summary>Matching sources ({observations.length})</summary><ObservationSources observations={observations} selectedId={selection.observation?.id} onSelect={selectObservation} /></details> : <ObservationSources observations={observations} selectedId={selection.observation?.id} onSelect={selectObservation} />}
                <CorrectionForm field={field.field} value={correction?.value ?? field.value ?? ""} observations={detail.result!.observations.filter((observation) => observation.field === field.field)} disabled={disabled} onSave={save} onSelect={selectObservation} />
              </article>;
            })}
            {!!detail.result?.rejected_candidates.length && <details className="wb-disclosure"><summary>Rejected extraction candidates ({detail.result.rejected_candidates.length})</summary><p className="field-help">These values are not accepted evidence.</p>{detail.result.rejected_candidates.map((candidate, index) => <p key={index}>{fieldLabel(candidate.field)}: {candidate.raw_value}: {candidate.reason}</p>)}</details>}
          </section>
          <section hidden={tab !== "findings"} aria-label="Findings" className="stack">{detail.result && !detail.result.findings.length && <p className="muted">No findings were reported by this run. This does not imply approval.</p>}{detail.result?.findings.map((finding) => <FindingReview key={finding.id} finding={finding} detail={detail} disabled={disabled} selectedId={selection.observation?.id} onSelect={selectObservation} onDocument={(version) => selectSource(version, 1)} onSave={save} />)}</section>
          <section hidden={tab !== "requirements"} aria-label="Requirements" className="stack"><PolicyRequirements detail={detail} selectedId={selection.observation?.id} onSelect={selectObservation} /></section>
          <section hidden={tab !== "notes"} aria-label="Case notes" className="stack"><h3>Operator notes</h3><Notes detail={detail} disabled={disabled} onSave={save} /></section>
          <section hidden={tab !== "audit"} aria-label="Audit history" className="stack"><h3>Case audit</h3><p className="field-help">Append-only history. Actor labels identify local operators, not authenticated identities.</p>{!detail.audit.length && <p className="muted">No audit events recorded.</p>}<ol className="wb-history">{detail.audit.map((event) => <li key={event.id}><strong>{fieldLabel(event.action.replaceAll(".", "_"))}</strong><p className="field-help">{event.actor} / <time dateTime={event.created_at}>{dateTime(event.created_at)}</time></p><details className="wb-disclosure"><summary>Event details</summary><pre>{JSON.stringify(event.detail, null, 2)}</pre></details></li>)}</ol></section>
        </div>
        <div className="wb-review-footer"><Approval detail={detail} disabled={disabled} onSave={save} /></div>
      </section>
    </div>
    {!detail.historical && !detail.evaluation_id && <DocumentActions detail={detail} disabled={disabled} onSave={save} />}
  </div>;
}

function Notes({ detail, disabled, onSave }: { detail: CaseDetail; disabled: boolean; onSave: SaveAction }) {
  const [message, setMessage] = useState("");
  const form = useForm<z.infer<typeof noteSchema>>({ resolver: zodResolver(noteSchema), defaultValues: { text: "" } });
  return <>{!detail.historical && <form className="stack" noValidate onSubmit={form.handleSubmit(async (values) => { if (disabled) return; const saved = await onSave({ endpoint: "notes", values }); setMessage(saved ? "Note saved." : "Note not saved. Your text is retained; see the request error above."); if (saved) form.reset(); })}><div className="field-group"><label htmlFor="review-note">New note / local operator</label><textarea id="review-note" rows={4} className="field" disabled={disabled} aria-invalid={!!form.formState.errors.text} aria-describedby="review-note-error" {...form.register("text")} /><p id="review-note-error" className="field-error">{form.formState.errors.text?.message}</p></div><Button type="submit" disabled={disabled || form.formState.isSubmitting}>Save note</Button><p role="status" className="field-help">{message}</p></form>}{!detail.notes.length && <p className="muted">No notes yet.</p>}<ol className="wb-history">{detail.notes.map((note) => <li key={note.id}><p className="wb-note">{note.text}</p><p className="field-help">{note.actor} / <time dateTime={note.created_at}>{dateTime(note.created_at)}</time></p></li>)}</ol></>;
}

function Approval({ detail, disabled, onSave }: { detail: CaseDetail; disabled: boolean; onSave: SaveAction }) {
  const [message, setMessage] = useState("");
  const form = useForm<z.infer<typeof rationaleSchema>>({ resolver: zodResolver(rationaleSchema), defaultValues: { rationale: "" } });
  return <div className="stack"><h3 id="human-approval" tabIndex={-1}>Human approval</h3><p className="field-help">Approval applies only to the current revision. Review the blockers above; a processing result is not approval.</p>{!detail.historical && <form className="stack" noValidate onSubmit={form.handleSubmit(async (values) => { if (disabled || !detail.readiness.can_approve) return; const saved = await onSave({ endpoint: "approve", values }); setMessage(saved ? "Approval confirmed by the API." : "Approval not confirmed. Your rationale is retained; refresh and review the blockers."); })}><div className="field-group"><label htmlFor="approval-rationale">Approval rationale</label><textarea id="approval-rationale" className="field" rows={3} disabled={disabled} aria-invalid={!!form.formState.errors.rationale} aria-describedby="approval-error approval-blocked" {...form.register("rationale")} /><p id="approval-error" className="field-error">{form.formState.errors.rationale?.message}</p></div><p id="approval-blocked" className="field-help">{detail.readiness.can_approve ? "No blockers reported. Confirm your review with a rationale of at least 10 characters." : "Approval unavailable until the listed blockers are resolved."}</p><Button type="submit" disabled={disabled || !detail.readiness.can_approve || form.formState.isSubmitting} aria-describedby="approval-blocked">Approve case</Button><p className="field-help" role="status">{message}</p></form>}{!!detail.approvals.length && <details className="wb-disclosure"><summary>Approval history ({detail.approvals.length})</summary><ol className="wb-history">{detail.approvals.map((approval) => <li key={approval.id}><strong>Revision {approval.revision}{approval.revision !== detail.case.revision ? " / superseded" : ""}</strong><p>{approval.rationale}</p><p className="field-help">{approval.actor} / {dateTime(approval.created_at)}</p></li>)}</ol></details>}</div>;
}

function DocumentActions({ detail, disabled, onSave }: { detail: CaseDetail; disabled: boolean; onSave: SaveAction }) {
  const health = useQuery({ queryKey: ["health"], queryFn: ({ signal }) => api<HealthResponse>("/api/health", { signal }), retry: false, refetchOnWindowFocus: false, staleTime: 60_000 });
  const [configuration, setConfiguration] = useState<"baseline" | "improved">("baseline");
  const [replacement, setReplacement] = useState("");
  const [message, setMessage] = useState("");
  const picker = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [acknowledged, setAcknowledged] = useState(false);
  const available = !health.isError && health.data?.configurations[configuration] === "available";
  return <details className="panel wb-document-actions"><summary>Manage documents and processing</summary><div className="wb-actions-grid"><section className="stack"><h2>Add or replace evidence</h2><p className="field-help">New evidence invalidates approval and starts a new baseline run. Original versions and past review decisions are retained.</p><form className="stack" onSubmit={async (event) => {
    event.preventDefault();
    if (disabled) return;
    const error = !files.length ? "Choose at least one document." : replacement && files.length !== 1 ? "A replacement requires exactly one file." : files.length > 20 ? "Choose no more than 20 files." : files.some((file) => !/\.(pdf|png|jpe?g)$/i.test(file.name) || !file.size || file.size > 20 * 1024 * 1024) ? "Use nonempty PDF, PNG or JPG files, up to 20 MB each. The server validates file signatures." : !acknowledged ? "Confirm that all documents are synthetic." : "";
    if (error) { setMessage(error); picker.current?.focus(); return; }
    const body = new FormData(); files.forEach((file) => body.append("files", file)); body.set("synthetic_only", "true"); if (replacement) body.set("replace_document_id", replacement);
    const saved = await onSave({ endpoint: "documents", values: body });
    if (saved) { setFiles([]); setAcknowledged(false); setReplacement(""); if (picker.current) picker.current.value = ""; }
    setMessage(saved ? "Documents accepted and baseline processing queued." : "Documents not confirmed. Your selection is retained; see the request error above.");
  }}><div className="field-group"><label htmlFor="replace-document">Action</label><select id="replace-document" className="field" disabled={disabled} value={replacement} onChange={(event) => setReplacement(event.target.value)}><option value="">Add documents to this packet</option>{detail.documents.map((document) => <option key={document.id} value={document.id}>Replace {document.name} / v{document.version}</option>)}</select></div><div className="field-group"><label htmlFor="attach-files">Synthetic PDF, PNG or JPG / up to 20 MB each</label><input ref={picker} id="attach-files" className="file-picker" type="file" accept="application/pdf,image/png,image/jpeg,.pdf,.png,.jpg,.jpeg" multiple={!replacement} required disabled={disabled} onChange={(event) => setFiles(Array.from(event.target.files ?? []))} />{!!files.length && <ul className="wb-selected-files">{files.map((file, index) => <li key={`${file.name}:${index}`}>{file.name} / {Math.ceil(file.size / 1024)} KB</li>)}</ul>}</div><label className="acknowledgement"><input type="checkbox" required disabled={disabled} checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} /><span>Every attached document contains synthetic data only. No real patient information.</span></label><Button type="submit" variant="secondary" disabled={disabled}>{replacement ? "Replace document and process" : "Add documents and process"}</Button><p role="status" className="field-help">{message}</p></form></section>
    <section className="stack"><h2>Reprocess the packet</h2><p className="field-help">Start a new extraction run from the current document versions. Earlier evidence links remain pinned to their original run. Prior approval is invalidated.</p><div className="field-group"><label htmlFor="reprocess-configuration">Processing configuration</label><select id="reprocess-configuration" className="field" value={configuration} disabled={disabled} onChange={(event) => setConfiguration(event.target.value as "baseline" | "improved")}><option value="baseline" disabled={health.data?.configurations.baseline !== "available"}>Baseline</option><option value="improved" disabled={health.data?.configurations.improved !== "available"}>Improved{health.data?.configurations.improved !== "available" ? ": unavailable" : ""}</option></select><p className="field-help">Baseline: {health.data?.configurations.baseline ?? "Checking availability…"}</p><p className="field-help">Improved: {health.data?.configurations.improved ?? "Checking availability…"}</p></div>{health.isError && <p role="alert" className="field-error">{health.error.message}</p>}<Button variant="ghost" disabled={health.isFetching} onClick={() => void health.refetch()}>Refresh availability</Button><Button disabled={disabled || !available} onClick={() => void onSave({ endpoint: "reprocess", values: { configuration } })}>{detail.case.status === "Failed" ? "Retry with a new run" : "Reprocess packet"}</Button><p className="field-help">Missing models are not silently replaced by baseline processing.</p></section></div></details>;
}
