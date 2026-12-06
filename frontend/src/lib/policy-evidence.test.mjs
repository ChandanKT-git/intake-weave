import assert from "node:assert/strict";
import test from "node:test";
import {
  isSupportedPolicyRequirement, policyFileProblem, policyPassageProblem,
  policyRequirementSchema, policySectionSchema, policySourceSchema, splitPolicyPassage,
} from "./policy-evidence.ts";

const source = {
  name: "synthetic.txt", media_type: "text/plain", byte_size: 40,
  sha256: "file-hash", text_sha256: "text-hash", text: "🧾\nRequired field: payer\n",
  offset_unit: "unicode_codepoint", offset_end: "exclusive", provenance: [],
};
const section = {
  id: "section-1", source_start: 2, source_end: 23, quote: "Required field: payer",
  source_text_sha256: "text-hash", page_number: 1,
};
// Python/code-point offsets: one astral symbol, one newline, 21 quoted points.
const requirement = {
  id: "requirement-1", policy_version_id: "version-1", chunk_id: "section-1",
  kind: "field", target: "payer", quote: section.quote, source_start: 2, source_end: 23,
  explanation: "Exact BASELINE presence requirement.", supported: true,
};

test("source highlighting uses exclusive Unicode code-point offsets, not UTF-16", () => {
  assert.deepEqual(splitPolicyPassage(source, section), { before: "🧾\n", quote: section.quote, after: "\n" });
  assert.equal(policyPassageProblem(source, section, requirement, "version-1"), null);
  for (const patch of [{ source_start: 3 }, { source_end: 24 }, { source_end: 2 }, { source_end: 100 }, { source_start: -1 }, { source_start: 2.5 }, { quote: "Changed wording" }]) {
    assert.equal(splitPolicyPassage(source, { ...section, ...patch }), null);
  }
  for (const patch of [{ offset_unit: "utf16" }, { offset_end: "inclusive" }]) {
    assert.equal(splitPolicyPassage({ ...source, ...patch }, section), null);
  }
});

test("provenance fails closed for mismatched version, passage, hashes and quotes", () => {
  assert.ok(policyPassageProblem(source, undefined, requirement, "version-1"));
  assert.ok(policyPassageProblem(source, { ...section, source_text_sha256: "other" }, requirement, "version-1"));
  assert.ok(policyPassageProblem(source, section, requirement, "newer-version"));
  for (const patch of [{ chunk_id: "another-passage" }, { source_start: 3 }, { source_end: 22 }, { quote: "Inferred rule" }]) {
    assert.ok(policyPassageProblem(source, section, { ...requirement, ...patch }, "version-1"));
  }
});

test("unsupported or unknown syntax is never presented as a supported rule", () => {
  assert.equal(isSupportedPolicyRequirement(requirement), true);
  assert.equal(isSupportedPolicyRequirement({ ...requirement, kind: "document" }), true);
  for (const patch of [{ kind: "unsupported" }, { kind: "clinical" }, { supported: false }]) {
    assert.equal(isSupportedPolicyRequirement({ ...requirement, ...patch }), false);
  }
});

test("untyped API provenance must satisfy local structural schemas", () => {
  assert.equal(policySourceSchema.safeParse(source).success, true);
  assert.equal(policySectionSchema.safeParse(section).success, true);
  assert.equal(policyRequirementSchema.safeParse(requirement).success, true);
  assert.equal(policySourceSchema.safeParse({ ...source, text: null }).success, false);
  assert.equal(policySourceSchema.safeParse({ ...source, provenance: [{ page_number: 1 }] }).success, false);
  assert.equal(policySectionSchema.safeParse({ ...section, source_start: "2" }).success, false);
  assert.equal(policyRequirementSchema.safeParse({ ...requirement, supported: "yes" }).success, false);
});

test("upload validates file extension, type, size and bounded filename", () => {
  const file = { name: "synthetic.txt", type: "text/plain", size: 100 };
  assert.equal(policyFileProblem(file), null);
  assert.equal(policyFileProblem({ ...file, name: "synthetic.PDF", type: "application/pdf" }), null);
  assert.equal(policyFileProblem({ ...file, type: "" }), null);
  assert.equal(policyFileProblem({ ...file, type: "application/octet-stream" }), null);
  assert.equal(policyFileProblem({ ...file, size: 20 * 1024 * 1024 }), null);
  for (const patch of [{ name: "policy.html" }, { type: "text/html" }, { name: "image.pdf", type: "image/png" }, { size: 0 }, { size: 20 * 1024 * 1024 + 1 }, { name: "x".repeat(201) + ".txt" }, { name: "bad\nname.txt" }]) {
    assert.ok(policyFileProblem({ ...file, ...patch }));
  }
});
