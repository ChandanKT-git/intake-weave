import { z } from "zod";

const count = z.number().int().nonnegative();
const id = z.string().min(1);
const jsonObject = z.record(z.string(), z.json());
export const configurationNames = ["baseline", "improved"] as const;
export type ConfigurationName = typeof configurationNames[number];

const caseSchema = z.object({
  case_id: id, case_key: id, runtime_case_id: id, run_id: id,
  configuration: z.enum(configurationNames), config_hash: id,
  configuration_snapshot: jsonObject, policy_snapshot: z.array(jsonObject),
  run_status: id, failed: z.boolean(), missing_observation: z.boolean(),
  fields: jsonObject, evidence: jsonObject, mismatches: jsonObject,
  missing_findings: z.array(z.json()), unexpected_findings: z.array(z.json()),
  retrieval: jsonObject.nullable(), attempts: z.array(jsonObject),
  retry_count: count.nullable(), latency_ms: z.number().nonnegative().nullable(), latency_scope: z.string(),
});
const configurationSchema = z.object({
  case_count: count, methodology: jsonObject, metrics: jsonObject,
  failures: z.object({
    attempts: z.array(z.object({ case_id: id, category: id, node: id, message: z.string(), attempt: count })),
    by_category: z.record(z.string(), count), measured_cases: count, unmeasured_cases: count,
  }),
  cases: z.array(caseSchema),
});
const reportSchema = z.object({
  schema_version: z.literal(1), evaluation_id: id, dataset: id, dataset_hash: id,
  inventory_hash: id, hash_scope: id, split: z.enum(["train", "dev", "test"]),
  case_count: count, total_runs: count,
  configurations: z.object({ baseline: configurationSchema.optional(), improved: configurationSchema.optional() }).strict(),
  comparisons: z.array(z.object({ case_key: id, differences: z.array(z.object({
    metric: id, baseline: z.json(), improved: z.json(), delta: z.number().optional(),
  })) })),
}).superRefine((report, ctx) => {
  const names = configurationNames.filter((name) => report.configurations[name]);
  const problem = (message: string) => ctx.addIssue({ code: "custom", message });
  if (!names.length || report.total_runs !== report.case_count * names.length) problem("Run count does not match configurations.");
  for (const name of names) {
    const config = report.configurations[name]!;
    if (config.case_count !== report.case_count || config.cases.length !== report.case_count) problem("Case counts differ.");
    if (new Set(config.cases.map((row) => row.case_key)).size !== config.cases.length) problem("Duplicate case keys.");
    if (config.cases.some((row) => row.configuration !== name)) problem("Case configuration differs.");
  }
  const keys = new Set(report.configurations[names[0]]?.cases.map((row) => row.case_key));
  if (names.some((name) => report.configurations[name]!.cases.some((row) => !keys.has(row.case_key)))) problem("Configuration case sets differ.");
  if (report.comparisons.some((row) => !keys.has(row.case_key)) || new Set(report.comparisons.map((row) => row.case_key)).size !== report.comparisons.length) problem("Invalid comparison case keys.");
});

export type EvaluationReport = z.infer<typeof reportSchema>;
export type EvaluationCase = z.infer<typeof caseSchema>;
export function parseEvaluationReport(value: unknown) { return reportSchema.safeParse(value); }

const metricSchema = z.object({
  value: z.number().nullable(), status: z.enum(["measured", "N/A"]),
  denominator: z.number().nonnegative(), numerator: z.number().optional(), reason: z.string().nullable().optional(),
  unmeasured_cases: count.optional(), eligible_cases: count.optional(), abstentions: count.optional(),
}).refine((metric) => metric.status === "measured"
  ? metric.value !== null && metric.denominator > 0
  : metric.value === null && Boolean(metric.reason), "Inconsistent metric measurement");

export function valueAt(value: unknown, path: string): unknown {
  return path.split(".").reduce<unknown>((current, key) =>
    current !== null && typeof current === "object" && !Array.isArray(current) && Object.hasOwn(current, key)
      ? Reflect.get(current, key) : undefined, value);
}

export function metricDisplay(value: unknown, unit: "ratio" | "ms" | "count" = "ratio") {
  const parsed = metricSchema.safeParse(value);
  if (!parsed.success) return { value: "N/A", detail: "Metric missing or invalid; no value inferred." };
  const m = parsed.data;
  const valueText = m.status === "N/A" ? "N/A" : unit === "ratio"
    ? `${(m.value! * 100).toLocaleString(undefined, { maximumFractionDigits: 2 })}%`
    : `${m.value!.toLocaleString(undefined, { maximumFractionDigits: 2 })}${unit === "ms" ? " ms" : ""}`;
  const parts = [m.reason, `${m.numerator === undefined ? "" : `Numerator ${m.numerator}; `}denominator ${m.denominator}`];
  if (m.unmeasured_cases !== undefined) parts.push(`${m.unmeasured_cases} unmeasured cases`);
  if (m.eligible_cases !== undefined) parts.push(`${m.eligible_cases} eligible cases`);
  if (m.abstentions !== undefined) parts.push(`${m.abstentions} abstentions`);
  return { value: valueText, detail: parts.filter(Boolean).join(" / ") };
}

export const coreMetrics: { path: string; label: string; unit?: "ms" | "count" }[] = [
  { path: "document_classification.accuracy", label: "Document classification accuracy" },
  { path: "document_classification.macro_f1", label: "Document macro F1 (fixed classes)" },
  { path: "page_classification.accuracy", label: "Page classification accuracy" },
  { path: "page_classification.macro_f1", label: "Page macro F1 (fixed classes)" },
  { path: "fields.precision", label: "Field precision" }, { path: "fields.recall", label: "Field recall" },
  { path: "fields.f1", label: "Field F1" }, { path: "fields.accuracy", label: "Field accuracy" },
  { path: "fields.exact_match", label: "Case exact match" }, { path: "fields.critical_error_rate", label: "Critical field error rate" },
  { path: "evidence.exact_correctness", label: "Evidence exact correctness" }, { path: "evidence.page_correctness", label: "Evidence page correctness" },
  { path: "evidence.exact_precision", label: "Evidence exact precision" }, { path: "evidence.exact_recall", label: "Evidence exact recall" },
  { path: "mismatches.precision", label: "Mismatch precision" }, { path: "mismatches.recall", label: "Mismatch recall" }, { path: "mismatches.f1", label: "Mismatch F1" },
  { path: "retrieval.recall_at_k", label: "Retrieval Recall@K" }, { path: "retrieval.mrr", label: "Retrieval MRR" }, { path: "retrieval.ndcg_at_k", label: "Retrieval nDCG@K" },
  { path: "requirement_accuracy", label: "Requirement accuracy" }, { path: "failure_rate", label: "Failure rate" },
  { path: "task_completion_rate", label: "Task completion rate" }, { path: "correction_rate", label: "Correction rate" },
  { path: "escalation_rate", label: "Escalation rate" }, { path: "unsupported_claim_rate", label: "Unsupported claim rate" },
  { path: "retries_per_case", label: "Retries per measured case", unit: "count" },
  { path: "latency.mean_ms", label: "Measured latency / mean", unit: "ms" }, { path: "latency.p95_ms", label: "Measured latency / P95", unit: "ms" },
  { path: "monetary_cost", label: "Monetary cost", unit: "count" },
];

export function caseLinks(row: Pick<EvaluationCase, "runtime_case_id" | "run_id">) {
  return { referral: `/referrals/${encodeURIComponent(row.runtime_case_id)}?run_id=${encodeURIComponent(row.run_id)}`, trace: `/traces?run_id=${encodeURIComponent(row.run_id)}` };
}
