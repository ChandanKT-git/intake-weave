import assert from "node:assert/strict";
import test from "node:test";
import { getDocument } from "pdfjs-dist/legacy/build/pdf.mjs";
import { evidenceBoxes, evidenceMatches, rotateBox, safeReturnTo, selectEvidence, validBox } from "./workbench-evidence.ts";

const box = { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.6 };
const page = { id: "v:1", document_version_id: "v", page_number: 1, width: 200, height: 100, rotation: 0, coordinate_system: "normalized_unrotated_cropbox", text: "🧾 Name: Sample", text_sha256: "same-source-hash", lines: [{ text: "Name: Sample", start: 2, end: 14, box }] };
const observation = { id: "o", run_id: "r", field: "patient_name", raw_value: "Sample", normalized_value: "sample", normalization_status: "valid", evidence: { id: "e", document_version_id: "v", page_id: "v:1", page_number: 1, quote: "Name: Sample", start: 2, end: 14, source_text_sha256: "same-source-hash", verified: true, boxes: [box] } };
const document = { id: "d", version_id: "v", name: "original.pdf", version: 1 };
const detail = { documents: [document], result: { run_id: "r", observations: [observation], documents: [{ ...document, pages: [page] }] }, job: { run_id: "r" } };

test("returnTo only accepts the local queue root, retaining its query", () => {
  assert.equal(safeReturnTo("/?status=Needs+review&page=2"), "/?status=Needs+review&page=2");
  for (const value of [null, "https://example.org", "//example.org", "/\\example.org", "javascript:alert(1)", "/referrals/other", "/%2f%2fexample.org", "/\n/example.org", "/?x=\u0000"]) assert.equal(safeReturnTo(value), "/");
});

test("deep links require a coherent run, immutable version, page and observation", () => {
  const params = new URLSearchParams("run_id=r&version=v&page=1&observation=o");
  assert.equal(selectEvidence(detail, params).observation, observation);
  for (const query of ["version=v&page=1", "run_id=r&page=1", "run_id=r&version=v", "run_id=other&version=v&page=1", "run_id=r&version=newer&page=1", "run_id=r&version=v&page=2", "run_id=r&version=v&page=0", "run_id=r&version=v&page=1.5", "run_id=r&version=v&page=1&observation=other", "run_id=r&version=v&page=1&page=2"]) {
    const selected = selectEvidence(detail, new URLSearchParams(query));
    assert.ok(selected.error, query);
    assert.equal(selected.document, undefined, "Invalid pins must never fall back to current evidence");
  }
});

test("grounding validates Unicode offsets, source identity, hash and literal raw value", () => {
  assert.equal(evidenceMatches(observation, page, "r"), true);
  assert.equal(evidenceMatches(observation, page, "different-run"), false);
  assert.equal(evidenceMatches({ ...observation, raw_value: "Unsupported" }, page, "r"), false);
  for (const change of [{ verified: false }, { start: 3 }, { end: 200 }, { quote: "Changed quote" }, { source_text_sha256: "changed" }, { document_version_id: "new" }, { page_id: "v:2" }, { page_number: 2 }]) assert.equal(evidenceMatches({ ...observation, evidence: { ...observation.evidence, ...change } }, page, "r"), false);
  assert.deepEqual(evidenceBoxes(observation, page, "r"), [box]);
  assert.deepEqual(evidenceBoxes(observation, { ...page, coordinate_system: "unknown" }, "r"), []);
  assert.deepEqual(evidenceBoxes(observation, { ...page, lines: [] }, "r"), []);
  assert.deepEqual(evidenceBoxes({ ...observation, evidence: { ...observation.evidence, boxes: [{ ...box, x0: 0.2 }] } }, page, "r"), []);
});

test("invalid geometry cannot produce highlights", () => {
  for (const invalid of [{ ...box, x0: -1 }, { ...box, y1: 2 }, { ...box, x0: NaN }, { ...box, x1: box.x0 }, { ...box, y1: Infinity }]) {
    assert.equal(validBox(invalid), false);
    assert.equal(rotateBox(invalid, 0), null);
  }
  assert.equal(rotateBox(box, 45), null);
});

function pdfBytes(rotation) {
  const objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>", `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /CropBox [30 40 230 140] /Rotate ${rotation} /Resources << >> /Contents 4 0 R >>`, "<< /Length 0 >>\nstream\n\nendstream"];
  let text = "%PDF-1.7\n";
  const offsets = [];
  objects.forEach((object, index) => { offsets.push(Buffer.byteLength(text)); text += `${index + 1} 0 obj\n${object}\nendobj\n`; });
  const xref = Buffer.byteLength(text);
  text += `xref\n0 5\n0000000000 65535 f \n${offsets.map((offset) => `${String(offset).padStart(10, "0")} 00000 n \n`).join("")}trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`;
  return new Uint8Array(Buffer.from(text));
}

test("normalized rotation agrees with real PDF.js viewports at every rotation and zoom, with a nonzero cropbox", async () => {
  for (const nativeRotation of [0, 90, 180, 270]) {
    const loading = getDocument({ data: pdfBytes(nativeRotation) });
    const pdf = await loading.promise;
    const original = await pdf.getPage(1);
    assert.deepEqual(original.view, [30, 40, 230, 140]);
    for (const extraRotation of [0, 90, 180, 270]) for (const scale of [0.5, 1, 1.75, 3]) {
      const rotation = (original.rotate + extraRotation) % 360;
      const viewport = original.getViewport({ scale, rotation });
      const [left, bottom, right, top] = original.view;
      const coordinates = viewport.convertToViewportRectangle([left + box.x0 * (right - left), top - box.y1 * (top - bottom), left + box.x1 * (right - left), top - box.y0 * (top - bottom)]);
      const expected = { x0: Math.min(coordinates[0], coordinates[2]) / viewport.width, y0: Math.min(coordinates[1], coordinates[3]) / viewport.height, x1: Math.max(coordinates[0], coordinates[2]) / viewport.width, y1: Math.max(coordinates[1], coordinates[3]) / viewport.height };
      const actual = rotateBox(box, rotation);
      for (const coordinate of ["x0", "y0", "x1", "y1"]) assert.ok(Math.abs(actual[coordinate] - expected[coordinate]) < 1e-10, `${nativeRotation}+${extraRotation} at ${scale}: ${coordinate}`);
    }
    await loading.destroy();
  }
});
