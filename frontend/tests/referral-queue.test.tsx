import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ReferralQueue } from "@/components/referral-queue";
import type { CaseList } from "@/lib/api";

const mocks = vi.hoisted(() => ({ api: vi.fn(), push: vi.fn(), replace: vi.fn(), params: "status=Needs+review&service=Cardiology&q=Synthetic&page=3" }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push, replace: mocks.replace }), useSearchParams: () => new URLSearchParams(mocks.params) }));
vi.mock("@/lib/api", () => ({ api: mocks.api }));
const response: CaseList = {
  items: [], total: 0, page: 3, page_size: 15, services: ["Cardiology"],
  stats: { total: 1, needs_review: 1, processing: 0, ready: 0, failed: 0, escalated: 0, mean_processing_ms: null, common_findings: [] },
};
beforeEach(() => {
  mocks.params = "status=Needs+review&service=Cardiology&q=Synthetic&page=3";
  mocks.api.mockReset().mockResolvedValue(response); mocks.push.mockReset();
});
afterEach(cleanup);
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ReferralQueue /></QueryClientProvider>);
  return userEvent.setup();
}

it("restores URL filters and resets pagination when sorting changes", async () => {
  const user = mount();
  await screen.findByRole("heading", { name: "No referrals on this page" });
  const request = new URL(mocks.api.mock.calls[0][0], "http://localhost");
  expect(Object.fromEntries(request.searchParams)).toEqual({ sort: "updated_at", order: "desc", page: "3", page_size: "15", q: "Synthetic", status: "Needs review", service: "Cardiology" });
  expect((screen.getByLabelText("Find a referral") as HTMLInputElement).value).toBe("Synthetic");
  await user.selectOptions(screen.getByLabelText("Sort by"), "patient_name");
  expect(mocks.push).toHaveBeenCalledWith("/?status=Needs+review&service=Cardiology&q=Synthetic&sort=patient_name", { scroll: false });
  await user.click(screen.getByRole("button", { name: "Sort ascending" }));
  expect(mocks.push).toHaveBeenCalledWith("/?status=Needs+review&service=Cardiology&q=Synthetic&order=asc", { scroll: false });
});

it("blocks an inverted date range without requesting misleading results", async () => {
  mocks.params = "from_date=2026-12-06&to_date=2026-12-01";
  mount();
  expect(screen.getByRole("heading", { name: "Check the date range" })).toBeTruthy();
  expect(mocks.api).not.toHaveBeenCalled();
});

it("distinguishes a request failure from an empty queue and retries", async () => {
  mocks.api.mockRejectedValueOnce(new Error("Test API unavailable"));
  const user = mount();
  expect(await screen.findByRole("heading", { name: "Couldn’t load referrals" })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Your queue starts with a packet" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("heading", { name: "No referrals on this page" })).toBeTruthy();
});

it("keeps a long unbroken patient name whole and names the row action with it", async () => {
  const longName = `Synthetic ${"Longname".repeat(24)} Reed`;
  const item = {
    id: "case-long", reference: "IW-LONGNAME01", revision: 1, status: "Needs review" as const,
    patient_name: longName, service: "Cardiology consultation", current_run_id: "run-long",
    created_at: "2026-12-06T09:00:00Z", updated_at: "2026-12-06T09:05:00Z",
    document_count: 4, open_finding_count: 2, processing_stage: null, configuration: "baseline",
  };
  mocks.api.mockResolvedValue({ ...response, items: [item], total: 1, page: 1 });
  mount();
  // The desktop table and the mobile card each carry the whole name, never a truncated copy.
  const links = await screen.findAllByRole("link", { name: longName });
  expect(links.map((link) => link.textContent)).toEqual([longName, longName]);
  expect(screen.getByRole("link", { name: `Open referral IW-LONGNAME01 for ${longName}` })).toBeTruthy();
});
