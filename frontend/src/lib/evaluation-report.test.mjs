import test from "node:test";
import assert from "node:assert/strict";
import { caseLinks, metricDisplay, parseEvaluationReport, valueAt } from "./evaluation-report.ts";

test("metrics preserve zero, denominators and unavailable reasons", () => {
  assert.equal(metricDisplay({ value: 0, numerator: 0, denominator: 20, status: "measured" }).value, "0%");
  assert.match(metricDisplay({ value: null, denominator: 0, status: "N/A", reason: "No assessed claims" }).detail, /No assessed claims/);
  assert.equal(metricDisplay({ value: 0, denominator: 0, status: "measured" }).value, "N/A");
  assert.equal(metricDisplay({ value: null, denominator: 1, status: "measured" }).value, "N/A");
  assert.equal(metricDisplay(undefined).value, "N/A");
  assert.equal(metricDisplay({ value: 25, denominator: 2, status: "measured" }, "ms").value, "25 ms");
});

test("metric lookup rejects inherited fields and run links remain local and pinned", () => {
  assert.equal(valueAt({}, "constructor.name"), undefined);
  assert.equal(valueAt({ fields: { accuracy: 0 } }, "fields.accuracy"), 0);
  const links = caseLinks({ runtime_case_id: "case/a", run_id: "r&other=1" });
  assert.equal(links.referral, "/referrals/case%2Fa?run_id=r%26other%3D1");
  assert.equal(links.trace, "/traces?run_id=r%26other%3D1");
});

test("report parsing fails closed on unsupported or incomplete reports", () => {
  for (const report of [null, {}, { schema_version: 2 }, { schema_version: 1, configurations: {} }]) {
    assert.equal(parseEvaluationReport(report).success, false);
  }
});
