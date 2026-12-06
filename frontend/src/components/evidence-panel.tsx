"use client";

import dynamic from "next/dynamic";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { evidenceBoxes, evidenceMatches, fieldLabel, type CaseDetail, type Observation, type PageArtifact, type selectEvidence } from "@/lib/workbench-evidence";

const DocumentViewer = dynamic(() => import("@/components/document-viewer"), {
  ssr: false,
  loading: () => <p className="wb-viewer-state" role="status">Loading original document viewer…</p>,
});

type Props = {
  detail: CaseDetail;
  selection: ReturnType<typeof selectEvidence>;
  runId: string;
  onSelect: (version: string, page: number, observation?: Observation) => void;
  onReturn: () => void;
};

export function EvidencePanel({ detail, selection, runId, onSelect, onReturn }: Props) {
  const { document: source, pageNumber, observation } = selection;
  const artifactQuery = useQuery({
    queryKey: ["page-artifact", runId, source?.version_id, pageNumber],
    queryFn: ({ signal }) => api<PageArtifact>(`/api/documents/${encodeURIComponent(source!.version_id)}/pages/${pageNumber}?run_id=${encodeURIComponent(runId)}`, { signal }),
    enabled: !!source && !!runId && !selection.page,
    retry: false,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const candidate = selection.page ?? artifactQuery.data;
  const artifact = candidate?.document_version_id === source?.version_id && candidate?.page_number === pageNumber ? candidate : undefined;
  const pages = detail.result?.documents.find((d) => d.version_id === source?.version_id)?.pages ?? [];
  const verified = !!observation && !!artifact && evidenceMatches(observation, artifact, runId);
  const boxes = evidenceBoxes(observation, artifact, runId);
  const text = Array.from(artifact?.text ?? "");
  return <section className="wb-evidence panel" aria-labelledby="evidence-heading">
    <div className="wb-pane-heading"><div><h2 id="evidence-heading" tabIndex={-1}>Evidence</h2></div><span className="badge">{detail.historical ? "Historical run" : "Synthetic"}</span></div>
    <div className="wb-pane-body stack">
      <Button variant="secondary" className="wb-return-review" onClick={onReturn}>Return to review</Button>
      <div className="field-group wb-document-picker"><label htmlFor="evidence-document">Document inventory ({detail.documents.length})</label><select id="evidence-document" className="field" value={source?.version_id ?? ""} onChange={(event) => onSelect(event.target.value, 1)}><option value="" disabled>Select a document</option>{detail.documents.map((document) => <option key={document.version_id} value={document.version_id}>{document.name} / v{document.version}</option>)}</select></div>
      {selection.error ? <div className="inline-alert" role="alert">{selection.error}</div> : !source ? <p className="muted">No documents are available in this run.</p> : <>
        <div className="stack"><h3 className="wb-source-name">{source.name}</h3><p className="field-help">Version {source.version} / {artifact ? fieldLabel(artifact.kind) : "Classification unavailable"}</p><details className="wb-disclosure"><summary>Immutable source identifiers</summary><dl className="wb-metadata"><dt>Run</dt><dd>{runId || "No extraction run"}</dd><dt>Version ID</dt><dd>{source.version_id}</dd><dt>Original SHA-256</dt><dd>{source.sha256}</dd>{observation && <><dt>Observation</dt><dd>{observation.id}</dd></>}</dl></details></div>
        <div className="wb-page-controls"><Button variant="secondary" disabled={pageNumber <= 1} onClick={() => onSelect(source.version_id, pageNumber - 1)}>Previous page</Button><label className="inline">Page<select className="field" aria-label="Original page" value={pageNumber} onChange={(event) => onSelect(source.version_id, Number(event.target.value))}>{(pages.length ? pages.map((page) => page.page_number) : [pageNumber]).map((number) => <option key={number} value={number}>{number}</option>)}</select></label><Button variant="secondary" disabled={!pages.some((page) => page.page_number === pageNumber + 1)} onClick={() => onSelect(source.version_id, pageNumber + 1)}>Next page</Button></div>
        {observation && <section className="wb-citation" aria-label="Selected observation"><div className="inline"><strong>{fieldLabel(observation.field)}: {observation.raw_value}</strong><span className="badge">{verified ? "Verified source span" : "Unverified citation"}</span></div><blockquote>{observation.evidence.quote}</blockquote><p className="field-help">{verified ? boxes.length ? "The source region is shown when the original geometry matches." : "No trustworthy bounding region is available. Use this exact excerpt and the original page." : "The citation could not be validated against this page. No highlight is shown."}</p><details className="wb-disclosure"><summary>Extraction details</summary><p className="field-help">{observation.method} / {observation.rule_version} / Normalization: {observation.normalization_status}</p>{observation.normalization_reason && <p>{observation.normalization_reason}</p>}<p className="field-help">{observation.confidence_meaning}{observation.confidence != null ? ` / Uncalibrated score: ${observation.confidence}` : ""}. Scores are not verified probabilities.</p></details></section>}
        <DocumentViewer key={`${source.version_id}:${pageNumber}`} document={source} artifact={artifact} pageNumber={pageNumber} boxes={boxes} />
        <section className="wb-text-evidence" aria-labelledby="text-evidence-heading"><h3 id="text-evidence-heading">Readable extracted text</h3>
          {artifact ? <><p className="field-help">{fieldLabel(artifact.method)} extraction / {fieldLabel(artifact.quality)}{artifact.method === "ocr" ? " / OCR is a transcription; compare it with the original." : ""}</p>{artifact.issue && <p className="inline-alert">{artifact.issue}</p>}<div className="wb-source-text" tabIndex={0}>{!artifact.text ? "No readable text is available. Inspect the original or attach a readable replacement." : verified && observation ? <>{text.slice(0, observation.evidence.start).join("")}<mark>{text.slice(observation.evidence.start, observation.evidence.end).join("")}</mark>{text.slice(observation.evidence.end).join("")}</> : artifact.text}</div></> : artifactQuery.isError ? <div className="inline-alert" role="alert"><p>{artifactQuery.error.message}</p><Button variant="secondary" onClick={() => void artifactQuery.refetch()}>Retry text</Button></div> : <p role="status">{runId ? "Loading page text…" : "Text extraction has not started."}</p>}
        </section>
      </>}
    </div>
  </section>;
}
