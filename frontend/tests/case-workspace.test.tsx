import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { CaseWorkspace } from "@/components/case-workspace";
import type { CaseDetail } from "@/lib/workbench-evidence";

const mocks = vi.hoisted(() => ({ api: vi.fn(), push: vi.fn(), replace: vi.fn(), search: "" }));
vi.mock("next/navigation", async () => {
  const { useSyncExternalStore } = await import("react");
  return {
    useRouter: () => ({ push: mocks.push, replace: mocks.replace }),
    usePathname: () => "/referrals/synthetic",
    useSearchParams: () => new URLSearchParams(useSyncExternalStore((notify) => {
      window.addEventListener("popstate", notify);
      return () => window.removeEventListener("popstate", notify);
    }, () => mocks.search)),
  };
});
vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api: mocks.api }));
const detail: CaseDetail = {
  case: { id: "synthetic", reference: "IW-SYNTHETIC", revision: 3, status: "Needs review", patient_name: "Synthetic operator test", service: null, current_run_id: null, created_at: "2026-12-06T00:00:00Z", updated_at: "2026-12-06T00:00:00Z", document_count: 0, open_finding_count: 0, processing_stage: null, configuration: "baseline" },
  result: null, documents: [], corrections: [], reviews: [], notes: [], audit: [], approvals: [], job: null, historical: false,
  readiness: { can_approve: false, blockers: ["Current processing is incomplete."], resolved_finding_ids: [], dismissed_finding_ids: [], verified_field_count: 0, policy_validation: "unverified" },
};
beforeEach(() => {
  mocks.search = "tab=notes&returnTo=%2F%3Fstatus%3DFailed";
  const navigate = (href: string) => { mocks.search = href.split("?")[1] ?? ""; window.dispatchEvent(new PopStateEvent("popstate")); };
  mocks.push.mockReset().mockImplementation(navigate);
  mocks.replace.mockReset().mockImplementation(navigate);
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true })));
  HTMLElement.prototype.scrollIntoView = vi.fn();
  mocks.api.mockReset().mockImplementation(async (path: string, init?: RequestInit) => {
    if (init?.method === "POST") throw new Error("Synthetic request rejected");
    return path === "/api/health" ? { configurations: { baseline: "available", improved: "unavailable" } } : structuredClone(detail);
  });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><CaseWorkspace id="synthetic" /></QueryClientProvider>);
  return userEvent.setup();
}

it("opens a pinned source and returns focus to the originating field", async () => {
  mocks.search = "tab=fields";
  const value = structuredClone(detail);
  value.case.current_run_id = "run-one";
  const source = { id: "document-one", version_id: "version-one", name: "synthetic.pdf", media_type: "application/pdf" as const, byte_size: 1024, sha256: "1".repeat(64), version: 1 };
  value.documents = [source];
  value.result = {
    schema_version: "1.0", case_id: value.case.id, run_id: "run-one", configuration: "baseline", configuration_version: "test-only", status: "Needs review", synthetic: true, ready: false,
    documents: [{ ...source, duplicate_names: [], pages: [{ id: "page-one", document_version_id: source.version_id, page_number: 1, width: 612, height: 792, rotation: 0, coordinate_system: "normalized_unrotated_cropbox", text: "Member ID: SYN-TEST", text_sha256: "2".repeat(64), lines: [], method: "digital", quality: "readable", kind: "referral_form", classification_reason: "Unit fixture" }] }],
    observations: [{ id: "observation-one", run_id: "run-one", field: "member_id", raw_value: "SYN-TEST", normalized_value: "SYN-TEST", normalization_status: "valid", method: "rule", rule_version: "test-only", confidence_meaning: "Not scored", evidence: { id: "evidence-one", document_version_id: source.version_id, document_name: source.name, page_id: "page-one", page_number: 1, quote: "Member ID: SYN-TEST", start: 0, end: 19, boxes: [], source_text_sha256: "2".repeat(64), verified: true } }],
    fields: [{ field: "member_id", value: "SYN-TEST", state: "matching", observation_ids: ["observation-one"], reason: "Unit fixture" }], findings: [], rejected_candidates: [], summary: "", policy_validation: "unverified",
  };
  mocks.api.mockImplementation(async (path: string) => path === "/api/health" ? { configurations: { baseline: "available", improved: "unavailable" } } : value);
  const user = mount();
  const sourceButton = await screen.findByRole("button", { name: /^SYN-TEST\s*Open evidence$/ });
  await user.click(sourceButton);
  const pin = new URLSearchParams(mocks.search);
  expect([pin.get("run_id"), pin.get("version"), pin.get("page"), pin.get("observation"), pin.get("pane")]).toEqual(["run-one", "version-one", "1", "observation-one", "evidence"]);
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Evidence" }));
  await user.click(screen.getByRole("button", { name: "Return to review" }));
  expect(document.activeElement).toBe(sourceButton);
  expect(new URLSearchParams(mocks.search).get("observation")).toBe("observation-one");
});

it("restores the URL pane independently of immutable evidence pins", async () => {
  mocks.search += "&run_id=run-one&version=version-one&page=2&observation=observation-one&pane=review";
  const user = mount();
  await screen.findByRole("heading", { name: "Synthetic operator test" });
  expect(document.querySelector(".workbench")?.getAttribute("data-mobile-pane")).toBe("review");
  await user.click(screen.getByRole("button", { name: "Evidence" }));
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Evidence" }));
  expect(HTMLElement.prototype.scrollIntoView).toHaveBeenCalledWith({ block: "start", behavior: "instant" });
  await user.click(screen.getByRole("button", { name: "Return to review" }));
  const saved = new URLSearchParams(mocks.search);
  expect(Object.fromEntries(["run_id", "version", "page", "observation", "pane"].map((key) => [key, saved.get(key)]))).toEqual({ run_id: "run-one", version: "version-one", page: "2", observation: "observation-one", pane: "review" });
  cleanup();
  mount();
  await screen.findByRole("heading", { name: "Synthetic operator test" });
  expect(document.querySelector(".workbench")?.getAttribute("data-mobile-pane")).toBe("review");
});

it("preserves the workbench structure while the referral loads", () => {
  mocks.api.mockImplementation(() => new Promise(() => {}));
  mount();
  const loading = screen.getByRole("status", { name: "Loading referral" });
  expect(loading.querySelectorAll(".wb-loading-pane")).toHaveLength(3);
  expect(screen.queryByRole("button", { name: "Approve case" })).toBeNull();
});

it("explains server blockers and prevents an approval mutation", async () => {
  const user = mount();
  await screen.findByRole("heading", { name: "Synthetic operator test" });
  expect(screen.getByText("Current processing is incomplete.")).toBeTruthy();
  const button = screen.getByRole("button", { name: "Approve case" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  await user.type(screen.getByLabelText("Approval rationale"), "Synthetic review cannot override blockers");
  await user.click(button);
  expect(mocks.api.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  expect(screen.getByRole("link", { name: "Back to referrals" }).getAttribute("href")).toBe("/?status=Failed");
});

it("preserves unsaved notes across pane changes and failed writes", async () => {
  const user = mount();
  const input = await screen.findByLabelText("New note / local operator");
  await user.type(input, "Synthetic note awaiting review");
  await user.click(screen.getByRole("button", { name: "Evidence" }));
  await user.click(screen.getByRole("button", { name: "Review" }));
  expect((input as HTMLTextAreaElement).value).toBe("Synthetic note awaiting review");
  expect(new URLSearchParams(mocks.search).get("pane")).toBe("review");
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Review the evidence" }));
  await user.click(screen.getByRole("button", { name: "Save note" }));
  expect(await screen.findByText("Synthetic request rejected")).toBeTruthy();
  expect((input as HTMLTextAreaElement).value).toBe("Synthetic note awaiting review");
  await waitFor(() => expect(mocks.api).toHaveBeenCalledWith("/api/cases/synthetic/notes", {
    method: "POST", body: JSON.stringify({ text: "Synthetic note awaiting review", expected_revision: 3 }),
  }));
});
