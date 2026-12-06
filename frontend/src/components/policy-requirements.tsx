"use client";

import Link from "next/link";
import { ObservationSources } from "@/components/finding-review";
import type { components } from "@/lib/api-types";
import { fieldLabel, type CaseDetail, type Observation } from "@/lib/workbench-evidence";

type Props = { detail: CaseDetail; selectedId?: string; onSelect: (observation: Observation) => void };
type PolicyEvaluation = components["schemas"]["PolicyEvaluation"];

export function PolicyRequirements({ detail, selectedId, onSelect }: Props) {
  const observations = detail.result?.observations ?? [];
  const original = <PolicySnapshot title="Original run result" policy={detail.result?.policy} validation={detail.result?.policy_validation ?? "not_run"} observations={observations} selectedId={selectedId} onSelect={onSelect} original />;
  return <div className="wb-policy stack">
    <h3>Synthetic policy requirements</h3>
    <p className="field-help">Administrative review only. Not clinical guidance or a coverage determination. Completed validation is not human approval.</p>
    {detail.historical || detail.evaluation_id ? <>
      <p className="wb-verification">Read-only evidence. Only the immutable original evaluation is shown. Historical and benchmark results do not represent current approval readiness.</p>
      {original}
    </> : <>
      <PolicySnapshot title="Current readiness" policy={detail.readiness.policy} validation={detail.readiness.policy_validation} observations={observations} selectedId={selectedId} onSelect={onSelect} />
      <details className="wb-disclosure"><summary>Compare immutable original run result</summary>{original}</details>
    </>}
  </div>;
}

function PolicySnapshot({ title, policy, validation, observations, selectedId, onSelect, original = false }: {
  title: string; policy?: PolicyEvaluation | null; validation: string; observations: Observation[];
  selectedId?: string; onSelect: Props["onSelect"]; original?: boolean;
}) {
  // Readiness can invalidate a sealed snapshot even when its internal evaluation completed.
  const status = validation === "not_run" ? "Not run" : !policy ? "Unavailable" : validation === "completed" && policy.status !== "completed" ? "Unverified" : fieldLabel(validation);
  const snapshotOnly = !original && status !== "Completed";
  return <section className="stack" aria-label={title}>
    <div className="inline"><h4>{title}</h4><span className="badge">{original ? "Recorded validation" : "Policy validation"}: {status}</span></div>
    <p className="field-help">{original ? "Immutable evaluation recorded when this run completed. Later corrections do not rewrite these states; this is not current readiness." : "Latest server evaluation, including reviewer corrections, against this run’s pinned policy versions. Approval readiness above remains authoritative."}</p>
    {!original && validation === "unverified" && <p className="wb-verification">Current policy validation is unverified. Snapshot states below do not confirm that current policies are validated. Review the approval blockers; reprocess if active policies have changed.</p>}
    {validation === "not_run" ? <p>Policy validation has not run. No evaluated requirements are available.</p> : !policy ? <p>No policy evaluation is available. No requirement conclusions have been inferred.</p> : <>
      <details className="wb-disclosure"><summary>Pinned policy versions ({policy.policy_versions.length})</summary>{policy.policy_versions.length ? <ul className="wb-policy-versions">{policy.policy_versions.map((version) => <li key={version}><Link className="button button--ghost" href={`/policies?${new URLSearchParams({ version_id: version })}`}>Policy version {version}</Link></li>)}</ul> : <p>No policy versions were recorded.</p>}</details>
      {!policy.requirements.length && <p>No evaluated requirements were returned. This does not imply that requirements are satisfied.</p>}
      {policy.requirements.map((requirement) => {
        const sources = observations.filter((observation) => requirement.observation_ids.includes(observation.id));
        const missingEvidence = requirement.observation_ids.some((id) => !sources.some((source) => source.id === id));
        return <article key={`${requirement.policy_version_id}:${requirement.id}`} className="wb-review-item stack">
          <h5>{fieldLabel(requirement.target) || "Unspecified target"}</h5>
          <div className="inline"><span className="badge">Kind: {fieldLabel(requirement.kind)}</span><span className="badge">{snapshotOnly ? "Snapshot state" : original ? "Recorded state" : "State"}: {fieldLabel(requirement.state)}</span></div>
          <p>{requirement.explanation}</p>
          <div className="wb-citation"><strong>Exact policy source quote</strong>{requirement.quote ? <blockquote>{requirement.quote}</blockquote> : <p>No source quote was recorded.</p>}</div>
          <p className="field-help">Source offsets [{requirement.source_start}, {requirement.source_end}) / Immutable policy version: {requirement.policy_version_id}</p>
          <Link className="button button--secondary wb-policy-link" href={`/policies?${new URLSearchParams({ version_id: requirement.policy_version_id, requirement_id: requirement.id })}`}>Inspect requirement in pinned policy</Link>
          <ObservationSources observations={sources} selectedId={selectedId} onSelect={onSelect} />
          {!requirement.observation_ids.length && <p className="field-help">No observation evidence was cited for this requirement.</p>}
          {missingEvidence && <p className="field-help">Some cited observations are unavailable in this run. No other evidence has been substituted.</p>}
        </article>;
      })}
      <details className="wb-disclosure"><summary>Retrieved policy passages ({policy.retrieval.length})</summary>
        <p className="field-help">Retrieval scores are uncalibrated ranking signals, not probabilities or requirement decisions.</p>
        {!policy.retrieval.length ? <p>No retrieved passages were recorded.</p> : policy.retrieval.map((passage) => <article className="wb-review-item stack" key={`${passage.policy_version_id}:${passage.chunk_id}`}>
          <p className="field-help">Rank {passage.rank} / Uncalibrated score: {passage.score}</p>
          <blockquote className="wb-policy-quote">{passage.quote}</blockquote>
          <Link className="button button--secondary wb-policy-link" href={`/policies?${new URLSearchParams({ version_id: passage.policy_version_id, section_id: passage.chunk_id })}`}>Inspect passage in pinned policy</Link>
        </article>)}
      </details>
    </>}
  </section>;
}
