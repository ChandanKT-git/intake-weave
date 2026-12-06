"use client";

import { useId, useState } from "react";
import { useForm, useWatch } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Button } from "@/components/ui/button";
import type { components } from "@/lib/api-types";
import { fieldLabel, type CaseDetail, type Observation, type SaveAction } from "@/lib/workbench-evidence";

const rationale = z.string().trim().min(10, "Explain your decision in at least 10 characters.").max(2000, "Use no more than 2,000 characters.");
const correctionSchema = z.object({ value: z.string().min(1, "Enter a value.").max(1000).refine((value) => !!value.trim(), "Enter a value."), observation_id: z.string(), rationale });
const reviewSchema = z.object({ disposition: z.enum(["valid", "invalid", "escalated"]), rationale });
export const rationaleSchema = z.object({ rationale });

export function ObservationSources({ observations, selectedId, onSelect }: { observations: Observation[]; selectedId?: string; onSelect: (observation: Observation) => void }) {
  return <div className="wb-sources">{observations.map((observation) => <button className="wb-source-button" key={observation.id} type="button" aria-pressed={selectedId === observation.id} onClick={() => onSelect(observation)}><strong>{observation.raw_value}</strong><span>{observation.evidence.document_name} / p. {observation.evidence.page_number}</span><span className="wb-source-action">Open evidence</span></button>)}</div>;
}

export function CorrectionForm({ field, value, observations, disabled, onSave, onSelect }: { field: string; value: string; observations: Observation[]; disabled: boolean; onSave: SaveAction; onSelect: (observation: Observation) => void }) {
  const id = useId();
  const [message, setMessage] = useState("");
  const form = useForm<z.infer<typeof correctionSchema>>({ resolver: zodResolver(correctionSchema), defaultValues: { value, observation_id: "", rationale: "" } });
  const values = useWatch({ control: form.control });
  const citation = observations.find((observation) => observation.id === values.observation_id);
  const supported = citation && citation.raw_value === values.value && citation.evidence.verified && citation.normalization_status === "valid";
  return <details className="wb-disclosure wb-correction"><summary>Correct {fieldLabel(field).toLowerCase()}</summary><form className="stack" noValidate onSubmit={form.handleSubmit(async (values) => {
    if (disabled) return;
    if (values.observation_id && !observations.some((observation) => observation.id === values.observation_id && observation.field === field)) { form.setError("observation_id", { message: "Select evidence from this field and run." }, { shouldFocus: true }); return; }
    const saved = await onSave({ endpoint: "corrections", values: { ...values, field, observation_id: values.observation_id || null } });
    setMessage(saved ? "Correction saved as a separate reviewer overlay." : "Not saved. Review the request error above; your input is retained.");
    if (saved) form.reset(values);
  })}>
    <p className="field-help">Local operator correction. Extraction output is preserved. Saving invalidates any current approval.</p>
    <div className="field-group"><label htmlFor={`${id}-source`}>Cited observation</label><select id={`${id}-source`} className="field" disabled={disabled} aria-invalid={!!form.formState.errors.observation_id} aria-describedby={`${id}-source-error`} {...form.register("observation_id", { onChange: (event) => { const observation = observations.find((item) => item.id === event.target.value); if (observation) { form.setValue("value", observation.raw_value, { shouldDirty: true, shouldValidate: true }); onSelect(observation); } } })}><option value="">No citation: asserted value (unverified)</option>{observations.map((observation) => <option key={observation.id} value={observation.id}>{observation.raw_value} / {observation.evidence.document_name} / p. {observation.evidence.page_number}</option>)}</select><p className="field-error" id={`${id}-source-error`}>{form.formState.errors.observation_id?.message}</p></div>
    <div className="field-group"><label htmlFor={`${id}-value`}>Corrected value</label><input id={`${id}-value`} className="field" disabled={disabled} aria-invalid={!!form.formState.errors.value} aria-describedby={`${id}-value-error ${id}-verification`} {...form.register("value")} /><p id={`${id}-value-error`} className="field-error">{form.formState.errors.value?.message}</p><p id={`${id}-verification`} className="wb-verification">{supported ? "Matches the cited raw value. The server will validate this correction." : "Unverified assertion: this value is not supported by the selected verified observation. It cannot satisfy verified-field readiness."}</p></div>
    <div className="field-group"><label htmlFor={`${id}-rationale`}>Correction rationale</label><textarea id={`${id}-rationale`} className="field" rows={3} disabled={disabled} aria-invalid={!!form.formState.errors.rationale} aria-describedby={`${id}-rationale-error`} placeholder="Explain why this source supports the correction (at least 10 characters)." {...form.register("rationale")} /><p id={`${id}-rationale-error`} className="field-error">{form.formState.errors.rationale?.message}</p></div>
    <Button type="submit" disabled={disabled || form.formState.isSubmitting}>Save correction</Button><p role="status" className="field-help">{message}</p>
  </form></details>;
}

export function FindingReview({ finding, detail, disabled, selectedId, onSelect, onDocument, onSave }: { finding: components["schemas"]["Finding"]; detail: CaseDetail; disabled: boolean; selectedId?: string; onSelect: (observation: Observation) => void; onDocument: (version: string) => void; onSave: SaveAction }) {
  const id = useId();
  const review = detail.reviews.filter((item) => item.finding_id === finding.id).at(-1);
  const [message, setMessage] = useState("");
  const form = useForm<z.infer<typeof reviewSchema>>({ resolver: zodResolver(reviewSchema), defaultValues: { disposition: "valid", rationale: "" } });
  const resolution = detail.readiness.resolved_finding_ids.includes(finding.id) ? "Resolved by current readiness evaluation" : detail.readiness.dismissed_finding_ids.includes(finding.id) ? "Dismissed with rationale" : "Unresolved";
  const canDismiss = finding.category === "conflict" || finding.category === "ambiguous";
  const observations = detail.result?.observations.filter((observation) => finding.observation_ids.includes(observation.id)) ?? [];
  return <article className="wb-review-item stack"><div className="inline"><span className="badge">{fieldLabel(finding.category)}</span><span className={finding.severity === "blocker" ? "badge badge--error" : "badge badge--info"}>{fieldLabel(finding.severity)}</span></div><h3>{finding.title}</h3><p>{finding.explanation}</p><p className="field-help">Resolution: <strong>{resolution}</strong> / Disposition: <strong>{review ? fieldLabel(review.disposition) : "Not reviewed"}</strong></p>{review && <p className="wb-quote">{review.rationale}</p>}
    <ObservationSources observations={observations} selectedId={selectedId} onSelect={onSelect} />
    {!observations.length && finding.document_version_ids.map((version) => { const document = detail.documents.find((item) => item.version_id === version); return document ? <Button key={version} variant="secondary" onClick={() => onDocument(version)}>Inspect {document.name}</Button> : null; })}
    {!detail.historical && <details className="wb-disclosure"><summary>Review finding</summary><form className="stack" noValidate onSubmit={form.handleSubmit(async (values) => { if (disabled) return; const saved = await onSave({ endpoint: "reviews", values: { ...values, finding_id: finding.id } }); setMessage(saved ? "Finding disposition saved. Resolution is evaluated separately." : "Not saved. Review the request error above; your input is retained."); if (saved) form.reset(values); })}>
      <p className="field-help">A valid finding confirms the issue; it does not resolve it. Only conflict and ambiguous findings can be dismissed as invalid.</p>
      <div className="field-group"><label htmlFor={`${id}-disposition`}>Disposition</label><select id={`${id}-disposition`} className="field" disabled={disabled} {...form.register("disposition")}><option value="valid">Valid: confirm the finding</option><option value="invalid" disabled={!canDismiss}>Invalid: dismiss with justification</option><option value="escalated">Escalated: needs further review</option></select></div>
      <div className="field-group"><label htmlFor={`${id}-rationale`}>Review rationale</label><textarea id={`${id}-rationale`} className="field" rows={3} disabled={disabled} aria-invalid={!!form.formState.errors.rationale} aria-describedby={`${id}-error`} {...form.register("rationale")} /><p id={`${id}-error`} className="field-error">{form.formState.errors.rationale?.message}</p></div><Button type="submit" disabled={disabled || form.formState.isSubmitting}>Save disposition</Button><p role="status" className="field-help">{message}</p>
    </form></details>}
  </article>;
}
