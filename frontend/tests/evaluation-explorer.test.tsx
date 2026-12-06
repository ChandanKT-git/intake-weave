import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { EvaluationExplorer } from "@/components/evaluation-explorer";

const mocks = vi.hoisted(() => ({ api: vi.fn(), push: vi.fn(), params: "evaluation_id=eval-id" }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }), useSearchParams: () => new URLSearchParams(mocks.params) }));
vi.mock("@/lib/api", () => ({ api: mocks.api }));

function detail() {
  return {
    id: "eval-id", dataset: "smoke-v1", dataset_hash: "frozen-hash", split: "dev",
    configurations: ["baseline"], status: "completed", total: 1,
    progress: { mapped: 1, terminal: 1, completed: 1, failed: 0, superseded: 0, queued: 0, running: 0 },
    error: null, created_at: "2026-12-06T00:00:00Z", completed_at: "2026-12-06T00:01:00Z",
    report: {
      schema_version: 1, evaluation_id: "eval-id", dataset: "smoke-v1", dataset_hash: "frozen-hash",
      inventory_hash: "inventory-hash", hash_scope: "Full frozen manifest", split: "dev", case_count: 1, total_runs: 1,
      configurations: { baseline: {
        case_count: 1, methodology: {},
        metrics: { fields: { precision: { value: 0, numerator: 0, denominator: 1, status: "measured" } }, requirement_accuracy: { value: null, numerator: 0, denominator: 0, status: "N/A", reason: "No independent requirement labels" } },
        failures: { attempts: [], by_category: {}, measured_cases: 1, unmeasured_cases: 0 },
        cases: [{ case_id: "authored", case_key: "synthetic-dev", runtime_case_id: "runtime", run_id: "frozen-run", configuration: "baseline", config_hash: "config-hash", configuration_snapshot: {}, policy_snapshot: [], run_status: "completed", failed: false, missing_observation: false, fields: {}, evidence: {}, mismatches: {}, missing_findings: [], unexpected_findings: [], retrieval: null, attempts: [], retry_count: 0, latency_ms: null, latency_scope: "Unmeasured in this test fixture" }],
      } }, comparisons: [],
    },
  };
}
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><EvaluationExplorer /></QueryClientProvider>);
  return userEvent.setup();
}
beforeEach(() => { mocks.params = "evaluation_id=eval-id"; mocks.api.mockReset(); });
afterEach(cleanup);
function respond(value: ReturnType<typeof detail>) {
  mocks.api.mockImplementation(async (path: string) => {
    if (path === "/api/health") return { configurations: { baseline: "available", improved: "unavailable" } };
    if (path.startsWith("/api/evaluations?")) return { items: [value], total: 1 };
    return value;
  });
}

it("retains list and report shapes while evaluation data loads", () => {
  mocks.api.mockImplementation(() => new Promise(() => {}));
  mount();
  expect(screen.getByRole("status", { name: "Loading evaluations" }).querySelectorAll(".skeleton").length).toBeGreaterThan(0);
  expect(screen.getByRole("status", { name: "Loading selected evaluation" }).querySelectorAll(".skeleton-line")).toHaveLength(6);
  expect(screen.queryByRole("heading", { name: "Configuration comparison" })).toBeNull();
});

it("keeps an empty evaluation list free of pagination and duplicate prompts", async () => {
  mocks.params = "";
  mocks.api.mockImplementation(async (path: string) => path === "/api/health"
    ? { configurations: { baseline: "available", improved: "unavailable" } }
    : { items: [], total: 0 });
  mount();
  expect(await screen.findByText("No evaluations recorded.")).toBeTruthy();
  expect(screen.queryByRole("navigation", { name: "Evaluation pages" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Select an evaluation" })).toBeNull();
});

it("renders measured zero, N/A reasons and immutable run links", async () => {
  respond(detail());
  const user = mount();
  expect(await screen.findByRole("heading", { name: "Configuration comparison" })).toBeTruthy();
  expect(screen.getByText("0%")).toBeTruthy();
  expect(screen.getByText(/No independent requirement labels/, { selector: "span" })).toBeTruthy();
  expect(screen.getAllByText("Not selected / no run").length).toBeGreaterThan(0);
  await user.click(screen.getByText("All baseline case runs (1)"));
  expect(screen.getByRole("link", { name: "Open synthetic-dev baseline referral" }).getAttribute("href")).toBe("/referrals/runtime?run_id=frozen-run");
  expect(screen.getByRole("link", { name: "Open synthetic-dev baseline trace" }).getAttribute("href")).toBe("/traces?run_id=frozen-run");
});

it("refuses a report with a mismatched frozen manifest", async () => {
  const value = detail(); value.report.dataset_hash = "other-hash"; respond(value); mount();
  expect(await screen.findByText(/unsupported, incomplete, or mismatched structure/)).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Configuration comparison" })).toBeNull();
});

it("does not substitute a report for an ambiguous URL pin", async () => {
  mocks.params = "evaluation_id=eval-id&evaluation_id=other";
  respond(detail()); mount();
  expect(await screen.findByRole("heading", { name: "Invalid evaluation link" })).toBeTruthy();
  expect(mocks.api.mock.calls.some(([path]) => path === "/api/evaluations/eval-id")).toBe(false);
});
