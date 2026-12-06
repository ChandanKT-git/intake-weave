"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, RefreshCw, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { components } from "@/lib/api-types";
import {
  isSupportedPolicyRequirement, policyFileProblem, policyPassageProblem,
  policyRequirementSchema, policySectionSchema, policySourceSchema, splitPolicyPassage,
  type PolicySource,
} from "@/lib/policy-evidence";
import "@/styles/operations.css";
import "@/styles/policies.css";

type PolicyView = components["schemas"]["PolicyView"];
type PolicyList = components["schemas"]["PolicyList"];

export function PolicyExplorer() {
  const params = useSearchParams();
  const router = useRouter();
  const selected = params.get("version_id");
  const invalidPin = params.getAll("version_id").length > 1 || (params.has("version_id") && !selected);
  const policies = useQuery({ queryKey: ["policies"], queryFn: ({ signal }) => api<PolicyList>("/api/policies", { signal }) });
  function chooseVersion(id: string) {
    const next = new URLSearchParams(params.toString());
    next.set("version_id", id);
    next.delete("requirement_id");
    next.delete("section_id");
    router.push(`/policies?${next}`, { scroll: false });
  }
  return <div className="policy-explorer">
    <div className="page-header"><div><h1>Synthetic policies</h1><p>Inspect versioned administrative requirements and their original source passages.</p></div><FileText size={24} aria-hidden="true" /></div>
    <div className="inline-alert"><p><strong>Synthetic administrative review only.</strong> Not clinical guidance, a benefit promise, or a coverage determination. Unsupported language is never converted into an inferred rule.</p></div>
    <PolicyUpload onUploaded={chooseVersion} />
    <div className="operations-layout policy-layout">
      <section className="panel" aria-labelledby="policy-versions-heading">
        <div className="panel-body inline"><h2 id="policy-versions-heading">Policy versions</h2><Button variant="ghost" size="icon" aria-label="Refresh policy versions" disabled={policies.isFetching} onClick={() => void policies.refetch()}><RefreshCw size={18} aria-hidden="true" /></Button></div>
        {policies.isPending ? <p className="panel-body" role="status">Loading policy versions…</p> : policies.isError ? <div className="panel-body stack" role="alert"><p>{policies.error.message}</p><Button variant="secondary" onClick={() => void policies.refetch()}>Retry loading policies</Button></div> : !policies.data.items.length ? <div className="panel-body stack"><p>No synthetic policies uploaded.</p><p className="text-small muted">Upload a policy above to create its first version. No sample policies are assumed.</p></div> : <ul className="record-list">{policies.data.items.map((policy) => <li key={policy.id}><button className="record-select" aria-pressed={!invalidPin && selected === policy.id} onClick={() => chooseVersion(policy.id)}><span className="record-title">{policy.policy_key}</span><span className="text-small muted">Version {policy.version} / declared {policy.declared_version}</span><span className="text-small">{policy.service} / {policy.payer}</span><span className={`badge${policy.active ? " badge--success" : ""}`}>{policy.active ? "Active for new runs" : "Historical version"}</span></button></li>)}</ul>}
      </section>
      {invalidPin ? <section className="panel panel-body stack" role="alert"><h2>Invalid version link</h2><p>Select one policy version. This link does not identify a unique version; no active version has been substituted.</p></section> : selected ? <PolicyDetail key={selected} id={selected} /> : <section className="panel state-panel"><FileText size={28} aria-hidden="true" /><h2>Select a policy version</h2><p>View recorded requirements, exact source offsets, and parsing provenance. Your selection stays pinned in the URL, including historical versions.</p></section>}
    </div>
  </div>;
}

function PolicyUpload({ onUploaded }: { onUploaded: (id: string) => void }) {
  const cache = useQueryClient();
  const picker = useRef<HTMLInputElement>(null);
  const acknowledgement = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  const [ackError, setAckError] = useState(false);
  const upload = useMutation({
    mutationFn: async (selectedFile: File) => {
      const body = new FormData();
      body.append("files", selectedFile);
      body.append("synthetic_only", "true");
      const result = await api<PolicyView>("/api/policies", { method: "POST", body });
      if (!result?.id) throw new Error("The API did not return a policy version. Refresh the list before retrying; the upload may have been saved.");
      return result;
    },
    onSuccess: (result) => {
      void cache.invalidateQueries({ queryKey: ["policies"] });
      void cache.invalidateQueries({ queryKey: ["policy"] });
      void cache.invalidateQueries({ queryKey: ["cases"] });
      void cache.invalidateQueries({ queryKey: ["case"] });
      setFile(null);
      setAcknowledged(false);
      if (picker.current) picker.current.value = "";
      onUploaded(result.id);
    },
  });
  return <details className="panel policy-upload">
    <summary><Upload size={18} aria-hidden="true" /><span>Upload a synthetic policy</span></summary>
    <form className="panel-body stack" noValidate aria-busy={upload.isPending} onSubmit={(event) => {
      event.preventDefault();
      if (upload.isPending) return;
      const problem = file ? policyFileProblem(file) : "Choose one policy file.";
      setFileError(problem);
      setAckError(!acknowledged);
      if (problem) { picker.current?.focus(); return; }
      if (!acknowledged) { acknowledgement.current?.focus(); return; }
      upload.mutate(file!);
    }}>
      <div className="policy-upload-fields">
        <div className="field-group"><label htmlFor="policy-file">Policy file</label><input ref={picker} id="policy-file" name="files" className="file-picker" type="file" accept=".txt,.pdf,text/plain,application/pdf" disabled={upload.isPending} aria-invalid={Boolean(fileError)} aria-describedby={`policy-file-help${fileError ? " policy-file-error" : ""}`} onChange={(event) => {
          const next = event.currentTarget.files?.[0] ?? null;
          setFile(next); setFileError(next ? policyFileProblem(next) : null); setAcknowledged(false); setAckError(false); upload.reset();
        }} /><p id="policy-file-help" className="field-help">One UTF-8 TXT or digitally readable PDF, up to 20 MB. Scanned PDFs and OCR are not supported.</p>{fileError && <p id="policy-file-error" className="field-error" role="alert">{fileError}</p>}</div>
        <div className="stack text-small"><p>Include the exact line <code>Synthetic demo only</code> and metadata lines for <code>ID</code>, <code>Version</code>, <code>Service</code>, <code>Payer</code>, and <code>Effective from</code> (YYYY-MM-DD).</p><p className="muted">Each metadata line uses “Label: value”. Recognized requirement lines use “Required document: type” or “Required field: field”. Other language remains unsupported; the API validates the policy.</p></div>
      </div>
      <div className="inline-alert"><p><strong>Uploading changes the active policy.</strong> A new version invalidates completed cases’ prior approvals and requires reprocessing. Existing runs keep their pinned policy versions; uploading does not automatically reprocess referrals.</p></div>
      <div className="field-group"><label className="acknowledgement" htmlFor="policy-synthetic"><input ref={acknowledgement} id="policy-synthetic" name="synthetic_only" type="checkbox" checked={acknowledged} disabled={upload.isPending} aria-invalid={ackError} aria-describedby={ackError ? "policy-ack-error" : undefined} onChange={(event) => { setAcknowledged(event.target.checked); setAckError(false); }} /><span>I confirm this policy contains synthetic demo data only, with no real patient information.</span></label>{ackError && <p id="policy-ack-error" className="field-error" role="alert">Confirm synthetic-only content before uploading.</p>}</div>
      {upload.isError && <div className="inline-alert" role="alert"><div><strong>Upload not confirmed.</strong><p>{upload.error.message}</p><p>Your file is retained. If the connection was interrupted, refresh policy versions before retrying to avoid creating a duplicate version.</p></div></div>}
      {upload.isSuccess && <div className="inline-alert" role="status"><div><strong>Policy version {upload.data.version} uploaded.</strong><p>Reprocess affected referrals before reviewing or approving them again.</p><Link className="button button--secondary" href="/">Open referrals</Link></div></div>}
      <div className="inline"><Button type="submit" disabled={upload.isPending} aria-busy={upload.isPending}><Upload size={16} aria-hidden="true" />{upload.isPending ? "Uploading policy…" : "Upload policy"}</Button><p className="text-small muted" role="status">{upload.isPending ? "Parsing and indexing the source. Keep this page open." : "Files are sent only when you upload."}</p></div>
    </form>
  </details>;
}

function PolicyDetail({ id }: { id: string }) {
  const policy = useQuery({ queryKey: ["policy", id], queryFn: ({ signal }) => api<PolicyView>(`/api/policies/${encodeURIComponent(id)}`, { signal }) });
  if (policy.isPending) return <section className="panel panel-body" role="status">Loading the pinned policy version…</section>;
  if (policy.isError) return <section className="panel panel-body stack" role="alert"><h2>Policy version unavailable</h2><p>{policy.error.message}</p><p className="text-small muted">No other version has been substituted. Retry or select a version from the list.</p><Button variant="secondary" onClick={() => void policy.refetch()}>Retry loading version</Button></section>;
  if (policy.data.id !== id) return <section className="panel panel-body" role="alert">The API response does not match the pinned version. Select the version again; no source is shown.</section>;
  return <PolicyContent policy={policy.data} />;
}

function PolicyContent({ policy }: { policy: PolicyView }) {
  const params = useSearchParams();
  const router = useRouter();
  const sourceRef = useRef<HTMLElement>(null);
  const sourceDetails = useRef<HTMLDetailsElement>(null);
  const requirementId = params.get("requirement_id");
  const sectionId = params.get("section_id");
  useEffect(() => {
    if (requirementId || sectionId) {
      if (sourceDetails.current) sourceDetails.current.open = true;
      sourceRef.current?.focus({ preventScroll: true });
      sourceRef.current?.scrollIntoView({ block: "nearest" });
    }
  }, [requirementId, sectionId]);
  const sourceResult = policySourceSchema.safeParse(policy.source);
  const sectionsResult = policySectionSchema.array().safeParse(policy.sections);
  const requirementsResult = policyRequirementSchema.array().safeParse(policy.requirements);
  if (!sourceResult.success || !sectionsResult.success || !requirementsResult.success) return <section className="panel panel-body stack" role="alert"><h2>Policy provenance unavailable</h2><p>This version’s source or requirement metadata is incomplete. No provenance has been inferred. Refresh the page or check the backend response.</p></section>;
  const source = sourceResult.data;
  const sections = sectionsResult.data;
  const requirements = requirementsResult.data;
  const requirement = requirementId ? requirements.find((item) => item.id === requirementId) : undefined;
  const section = requirement ? sections.find((item) => item.id === requirement.chunk_id) : sections.find((item) => item.id === sectionId);
  const invalidSelection = params.getAll("requirement_id").length > 1 || params.getAll("section_id").length > 1
    || (params.has("requirement_id") && !requirement) || (params.has("section_id") && !sectionId)
    || (params.has("requirement_id") && params.has("section_id"));
  const selectionProblem = invalidSelection ? "The link does not identify one recorded requirement or passage in this version. No source highlight is shown."
    : requirementId || sectionId ? policyPassageProblem(source, section, requirement, policy.id) : null;
  const split = !selectionProblem && section ? splitPolicyPassage(source, section) : null;
  function inspect(kind: "requirement_id" | "section_id", value: string) {
    const next = new URLSearchParams(params.toString());
    next.delete("requirement_id"); next.delete("section_id");
    if (value) next.set(kind, value);
    router.push(`/policies?${next}`, { scroll: false });
    if (value) {
      if (sourceDetails.current) sourceDetails.current.open = true;
      sourceRef.current?.focus();
    }
  }
  return <section className="panel policy-detail" aria-labelledby="policy-detail-heading">
    <div className="panel-body stack">
      <div className="inline"><h2 id="policy-detail-heading">{policy.policy_key}</h2><span className={`badge${policy.active ? " badge--success" : ""}`}>{policy.active ? "Active for new runs" : "Historical / not active"}</span></div>
      <p className="text-small muted">{policy.active ? "This is the active version for new runs. Applicability still depends on service, payer, and effective date." : "This version is preserved for historical review. New runs use the active version; existing runs retain their original policy snapshot."}</p>
      <dl className="metadata-grid"><div><dt>Stored version</dt><dd>{policy.version}</dd></div><div><dt>Declared version</dt><dd>{policy.declared_version}</dd></div><div><dt>Service</dt><dd>{policy.service}</dd></div><div><dt>Payer</dt><dd>{policy.payer}</dd></div><div><dt>Effective from</dt><dd>{policy.effective_from}</dd></div><div><dt>Index status / parser</dt><dd>{policy.index_status} / {policy.parser_version}</dd></div><div><dt>Version ID (URL-pinned)</dt><dd className="policy-id">{policy.id}</dd></div><div><dt>Document ID</dt><dd className="policy-id">{policy.document_id}</dd></div></dl>
      {policy.index_status !== "ready" && <p className="inline-alert">This version’s index is not ready. Do not treat its requirements as a complete indexed policy.</p>}
      <p className="text-small muted">{policy.disclaimer || "Synthetic demo only; not clinical guidance or a coverage determination."}</p>
    </div>
    <section className="panel-body policy-divider stack" aria-labelledby="policy-requirements-heading">
      <div><h3 id="policy-requirements-heading">Recorded requirements <span className="muted">({requirements.length})</span></h3><p className="text-small muted">Parser output, not a case evaluation. Source wording is preserved exactly.</p></div>
      {!requirements.length ? <p>No requirements are recorded for this version.</p> : <ol className="policy-requirements">{requirements.map((item, index) => <li key={item.id} className="stack">
        <div className="inline"><h4>Requirement {index + 1}</h4><span className="badge">{isSupportedPolicyRequirement(item) ? "Supported syntax" : "Unsupported language"}</span></div>
        <blockquote className="policy-quote">{item.quote}</blockquote>
        {isSupportedPolicyRequirement(item) ? <p className="text-small">{item.kind === "document" ? "Required document" : "Required field"}: <strong>{item.target}</strong></p> : <p className="text-small"><strong>No rule was inferred.</strong> Independent interpretation is required; this wording is not an executable requirement.</p>}
        <p className="text-small muted">{item.explanation}</p>
        <details className="policy-provenance"><summary>Requirement provenance</summary><dl className="metadata-grid text-small"><div><dt>Requirement ID</dt><dd>{item.id}</dd></div><div><dt>Policy version ID</dt><dd>{item.policy_version_id}</dd></div><div><dt>Passage ID</dt><dd>{item.chunk_id}</dd></div><div><dt>Source offsets [start, end)</dt><dd>[{item.source_start}, {item.source_end})</dd></div><div><dt>Recorded kind</dt><dd>{item.kind}</dd></div><div><dt>Recorded target</dt><dd>{item.target}</dd></div></dl></details>
        <div><Button variant="secondary" aria-label={`View requirement ${index + 1} in source`} onClick={() => inspect("requirement_id", item.id)}>View in source</Button></div>
      </li>)}</ol>}
    </section>
    <section ref={sourceRef} id="policy-source" tabIndex={-1} className="panel-body policy-divider stack" aria-labelledby="policy-source-heading">
      <div><h3 id="policy-source-heading">Source text & provenance</h3><p className="text-small muted">Plain text from this immutable version. Offsets are zero-based Unicode code points; the end is exclusive.</p></div>
      <dl className="metadata-grid text-small"><div><dt>Original file</dt><dd>{source.name}</dd></div><div><dt>Media type / size</dt><dd>{source.media_type} / {source.byte_size.toLocaleString()} bytes</dd></div><div><dt>File SHA-256</dt><dd className="policy-id">{source.sha256}</dd></div><div><dt>Source text SHA-256</dt><dd className="policy-id">{source.text_sha256}</dd></div><div><dt>Recorded offset unit</dt><dd>{source.offset_unit}</dd></div><div><dt>Recorded offset end</dt><dd>{source.offset_end}</dd></div></dl>
      {selectionProblem && <p className="inline-alert" role="alert">{selectionProblem}</p>}
      {split && section && <div className="policy-selected stack" role="status"><h4>{requirement ? "Requirement source passage" : "Selected source passage"}</h4><p className="text-small">Offsets [{section.source_start}, {section.source_end}) / {section.page_number === null ? "Page not recorded" : `Page ${section.page_number}`} / Exact quote matches stored text.</p><blockquote className="policy-quote">{split.quote}</blockquote><p className="policy-id text-small">Passage {section.id}</p></div>}
      {(requirementId || sectionId || invalidSelection) && <div><Button variant="ghost" onClick={() => inspect("section_id", "")}>Clear source selection</Button></div>}
      <details ref={sourceDetails} className="policy-source-text"><summary>Full extracted source text</summary><pre tabIndex={0} aria-label="Full extracted policy source text">{split ? <>{split.before}<mark>{split.quote}</mark>{split.after}</> : source.text || "No source text recorded."}</pre></details>
      <SourceProvenance source={source} />
      <details className="policy-passages"><summary>Recorded passages ({sections.length})</summary>{!sections.length ? <p>No source passages recorded.</p> : <ol className="policy-requirements">{sections.map((item, index) => <li className="stack" key={item.id}><h4>Passage {index + 1}</h4><blockquote className="policy-quote">{item.quote}</blockquote><p className="text-small muted">[{item.source_start}, {item.source_end}) / {item.page_number === null ? "Page not recorded" : `Page ${item.page_number}`}</p><dl className="text-small"><dt>Passage ID</dt><dd className="policy-id">{item.id}</dd><dt>Source text SHA-256</dt><dd className="policy-id">{item.source_text_sha256}</dd></dl><div><Button variant="secondary" onClick={() => inspect("section_id", item.id)} aria-label={`View passage ${index + 1} in source`}>View in source</Button></div></li>)}</ol>}</details>
    </section>
  </section>;
}

function SourceProvenance({ source }: { source: PolicySource }) {
  return <details className="policy-provenance"><summary>Page extraction provenance ({source.provenance.length})</summary>{!source.provenance.length ? <p>No page extraction provenance recorded.</p> : <ol className="policy-requirements">{source.provenance.map((page, index) => <li key={`${page.page_number}:${index}`}><dl className="metadata-grid text-small"><div><dt>Source page</dt><dd>{page.page_number}</dd></div><div><dt>Extraction method</dt><dd>{page.method}</dd></div><div><dt>Source offsets [start, end)</dt><dd>[{page.source_start}, {page.source_end})</dd></div>{page.page_id && <div><dt>Page ID</dt><dd className="policy-id">{page.page_id}</dd></div>}<div className="policy-full-width"><dt>Page text SHA-256</dt><dd className="policy-id">{page.text_sha256}</dd></div></dl></li>)}</ol>}</details>;
}
