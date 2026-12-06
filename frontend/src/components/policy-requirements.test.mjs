import assert from "node:assert/strict";
import test from "node:test";
import { createRequire, registerHooks } from "node:module";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// Compile existing TSX for Node's test runner without a browser or new dependencies.
const sourceRoot = new URL("../", import.meta.url);
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      const base = new URL(specifier.slice(2), sourceRoot);
      const url = [".tsx", ".ts"].map((extension) => new URL(`${base.href}${extension}`)).find(existsSync);
      if (url) return { url: url.href, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url.startsWith(sourceRoot.href) && /\.tsx?$/.test(url)) {
      const { outputText } = ts.transpileModule(readFileSync(fileURLToPath(url), "utf8"), { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, esModuleInterop: true } });
      return { format: "commonjs", source: outputText, shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});
const require = createRequire(import.meta.url);
const { PolicyRequirements } = require("./policy-requirements.tsx");
const { FindingReview } = require("./finding-review.tsx");

const observation = { id: "observation-1", raw_value: "Synthetic payer", evidence: { document_name: "referral.pdf", document_version_id: "document-1", page_number: 2 } };
const requirement = { id: "requirement & 1", policy_version_id: "policy / 1", kind: "field", target: "payer", state: "missing", quote: "Required field: payer\nExact wording preserved.", source_start: 5, source_end: 56, explanation: "Original missing payer.", observation_ids: [observation.id] };
const original = { status: "completed", policy_versions: [requirement.policy_version_id], requirements: [requirement], retrieval: [], findings: [] };
const current = { ...original, requirements: [{ ...requirement, state: "satisfied", explanation: "Current corrected payer." }], retrieval: [{ chunk_id: "chunk & 1", policy_version_id: requirement.policy_version_id, rank: 3, score: -0.12345, quote: "Retrieved exact quote." }] };
const detail = { historical: false, result: { policy: original, policy_validation: "completed", observations: [observation] }, readiness: { policy: current, policy_validation: "completed", resolved_finding_ids: ["finding-1"], dismissed_finding_ids: [] }, reviews: [] };
const render = (value = detail) => renderToStaticMarkup(React.createElement(PolicyRequirements, { detail: value, onSelect() {} }));

function currentMarkup(value) {
  return render(value).split('<summary>Compare immutable original run result</summary>')[0];
}

test("current readiness and immutable original states remain separate with exact pinned source links", () => {
  const markup = render();
  assert.match(currentMarkup(detail), /Current readiness/);
  assert.match(currentMarkup(detail), /State: Satisfied/);
  assert.doesNotMatch(currentMarkup(detail), /Original missing payer/);
  assert.match(markup, /Original run result/);
  assert.match(markup, /Recorded state: Missing/);
  assert.match(markup, /Kind: Field/);
  assert.ok(markup.includes(requirement.quote));
  assert.ok(markup.includes('/policies?version_id=policy+%2F+1&amp;requirement_id=requirement+%26+1'));
  assert.ok(markup.includes('/policies?version_id=policy+%2F+1&amp;section_id=chunk+%26+1'));
  assert.match(markup, /Rank 3 \/ Uncalibrated score: -0.12345/);
  assert.match(markup, /not probabilities/);
});

test("stale snapshots cannot claim completed current validation from internal status", () => {
  const markup = currentMarkup({ ...detail, readiness: { ...detail.readiness, policy_validation: "unverified" } });
  assert.match(markup, /Policy validation: Unverified/);
  assert.match(markup, /Snapshot state: Satisfied/);
  assert.match(markup, /reprocess if active policies have changed/);
  assert.doesNotMatch(markup, /Policy validation: Completed/);
});

test("historical mode never shows cached readiness as current", () => {
  const markup = render({ ...detail, historical: true });
  assert.match(markup, /Historical run — read-only/);
  assert.match(markup, /Recorded state: Missing/);
  assert.doesNotMatch(markup, /Current corrected payer|Current readiness|State: Satisfied/);
});

test("unrun, unavailable and empty evaluations are explicit without falling back to original", () => {
  const unrun = currentMarkup({ ...detail, readiness: { policy_validation: "not_run", policy: null } });
  assert.match(unrun, /Policy validation has not run/);
  assert.doesNotMatch(unrun, /Original missing payer/);
  const unavailable = currentMarkup({ ...detail, readiness: { policy_validation: "completed", policy: null } });
  assert.match(unavailable, /Policy validation: Unavailable/);
  assert.match(unavailable, /No policy evaluation is available/);
  const empty = currentMarkup({ ...detail, readiness: { policy_validation: "unverified", policy: { ...current, requirements: [], retrieval: [], policy_versions: [] } } });
  for (const message of ["No evaluated requirements were returned", "No retrieved passages were recorded", "No policy versions were recorded"]) assert.ok(empty.includes(message));
});

test("requirement observation buttons preserve the existing selection callback and selected state", () => {
  let selected;
  const tree = PolicyRequirements({ detail, selectedId: observation.id, onSelect(value) { selected = value; } });
  function findButton(node) {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) return node.map(findButton).find(Boolean);
    if (node.type === "button" && node.props.className === "wb-source-button") return node;
    if (typeof node.type === "function") return findButton(node.type(node.props));
    return findButton(node.props?.children);
  }
  const button = findButton(tree);
  assert.equal(button.props["aria-pressed"], true);
  button.props.onClick();
  assert.equal(selected, observation);
  const missing = currentMarkup({ ...detail, result: { ...detail.result, observations: [] } });
  assert.match(missing, /Some cited observations are unavailable/);
  assert.doesNotMatch(missing, /wb-source-button/);
});

test("resolved policy findings use a generic readiness resolution label", () => {
  const finding = { id: "finding-1", category: "policy", severity: "blocker", title: "Missing payer", explanation: "Original finding", observation_ids: [], document_version_ids: [] };
  const markup = renderToStaticMarkup(React.createElement(FindingReview, { finding, detail, disabled: false, onSelect() {}, onDocument() {}, onSave() {} }));
  assert.match(markup, /Resolved by current readiness evaluation/);
  assert.doesNotMatch(markup, /Resolved by verified correction/);
});
