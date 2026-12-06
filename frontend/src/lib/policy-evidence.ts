import { z } from "zod";

const offset = z.number().int().nonnegative();
const range = { source_start: offset, source_end: offset };
const provenanceSchema = z.object({
  page_number: z.number().int().positive(), ...range,
  text_sha256: z.string(), method: z.string(), page_id: z.string().optional(),
});
export const policySourceSchema = z.object({
  name: z.string(), media_type: z.string(), byte_size: offset,
  sha256: z.string(), text_sha256: z.string(), text: z.string(),
  offset_unit: z.string(), offset_end: z.string(), provenance: z.array(provenanceSchema),
});
export const policySectionSchema = z.object({
  id: z.string(), quote: z.string(), ...range,
  source_text_sha256: z.string(), page_number: z.number().int().positive().nullable(),
});
export const policyRequirementSchema = z.object({
  id: z.string(), policy_version_id: z.string(), chunk_id: z.string(),
  kind: z.string(), target: z.string(), quote: z.string(), ...range,
  explanation: z.string(), supported: z.boolean(),
});
export type PolicySource = z.infer<typeof policySourceSchema>;
export type PolicySection = z.infer<typeof policySectionSchema>;
export type PolicyRequirement = z.infer<typeof policyRequirementSchema>;
export type PolicyPassage = Pick<PolicySection, "quote" | "source_start" | "source_end">;

/** Backend offsets count Unicode code points, not JavaScript UTF-16 units. */
export function splitPolicyPassage(source: PolicySource, passage: PolicyPassage) {
  const points = Array.from(source.text);
  const { source_start: start, source_end: end } = passage;
  if (source.offset_unit !== "unicode_codepoint" || source.offset_end !== "exclusive"
    || !Number.isSafeInteger(start) || !Number.isSafeInteger(end)
    || start < 0 || end <= start || end > points.length
    || points.slice(start, end).join("") !== passage.quote) return null;
  return { before: points.slice(0, start).join(""), quote: passage.quote, after: points.slice(end).join("") };
}

export function policyPassageProblem(source: PolicySource, section: PolicySection | undefined, requirement?: PolicyRequirement, versionId?: string): string | null {
  if (!section) return "The recorded source passage is unavailable. No source highlight is shown.";
  if (section.source_text_sha256 !== source.text_sha256 || !splitPolicyPassage(source, section)) {
    return "The passage does not match this source text, hash, or offset convention. No source highlight is shown.";
  }
  if (requirement && (requirement.policy_version_id !== versionId || requirement.chunk_id !== section.id
    || requirement.source_start !== section.source_start || requirement.source_end !== section.source_end
    || requirement.quote !== section.quote || !splitPolicyPassage(source, requirement))) {
    return "The requirement does not match this version and its recorded passage. No source highlight is shown.";
  }
  return null;
}

export function isSupportedPolicyRequirement(requirement: PolicyRequirement): boolean {
  return requirement.supported && ["document", "field"].includes(requirement.kind);
}

export function policyFileProblem(file: Pick<File, "name" | "size" | "type">): string | null {
  if (!file.name || file.name.length > 200 || /[\u0000-\u001f]/u.test(file.name)) return "Use a filename of 1–200 printable characters.";
  const extension = file.name.split(".").pop()?.toLowerCase();
  if (extension !== "txt" && extension !== "pdf") return "Choose a UTF-8 TXT or digitally readable PDF file.";
  const expected = extension === "txt" ? "text/plain" : "application/pdf";
  if (file.type && file.type !== expected && file.type !== "application/octet-stream") return "The file type does not match its TXT or PDF extension.";
  if (!file.size) return "This file is empty. Choose a readable policy.";
  if (file.size > 20 * 1024 * 1024) return "This file exceeds 20 MB. Choose a smaller policy.";
  return null;
}
