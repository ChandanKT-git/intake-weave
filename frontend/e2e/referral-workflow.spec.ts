import { test, expect, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import type { CaseDetail } from "../src/lib/workbench-evidence";

const root = path.resolve(__dirname, "../..");
let fixtures: string;
const documents = ["referral_form.pdf", "clinical_note.pdf", "insurance_card.pdf", "service_order.pdf"];

test.beforeAll(async ({ request }) => {
  const health = await request.get("/api/health");
  expect(health.ok(), "Start make dev and seed synthetic policies before browser tests.").toBeTruthy();
  fixtures = mkdtempSync(path.join(tmpdir(), "intake-weave-browser-"));
  execFileSync(path.join(root, "backend/.venv/bin/python"), ["-c", `
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / 'backend/tests'))
from conftest import write_pdf, VALUES, DOC_FIELDS
folder = Path(sys.argv[2])
for title, keys in DOC_FIELDS.items():
    write_pdf(folder / (title.replace(' ', '_').lower() + '.pdf'), title, {k: VALUES[k] for k in keys})
write_pdf(folder / 'conflicting_card.pdf', 'Insurance card', {**{k: VALUES[k] for k in DOC_FIELDS['Insurance card']}, 'Member ID': 'SYN-CONFLICT'})
write_pdf(folder / 'replacement_order.pdf', 'Service order', {**{k: VALUES[k] for k in DOC_FIELDS['Service order']}, 'Signature': 'Synthetic Provider 02'})
(folder / 'broken.pdf').write_bytes(b'%PDF-this is corrupt')
`, root, fixtures]);
});
test.afterAll(() => { if (fixtures) rmSync(fixtures, { recursive: true, force: true }); });

async function upload(page: Page, names: string[]) {
  await page.goto("/?status=all&q=Synthetic&upload=1");
  await page.getByLabel("Or choose files from your device").setInputFiles(names.map((name) => path.join(fixtures, name)));
  await page.getByRole("checkbox", { name: /I confirm that every document/ }).check();
  await page.getByRole("button", { name: "Upload packet", exact: true }).click();
  await expect(page).toHaveURL(/\/referrals\/[^/?]+\?returnTo=/);
  return new URL(page.url()).pathname.split("/").at(-1)!;
}
async function current(page: Page, id: string): Promise<CaseDetail> {
  const response = await page.request.get(`/api/cases/${id}`);
  expect(response.ok()).toBeTruthy();
  return response.json();
}
async function reviewPane(page: Page) {
  if ((page.viewportSize()?.width ?? 1440) <= 768) await page.getByRole("button", { name: "Review", exact: true }).click();
}
async function complete(page: Page, id: string) {
  await expect.poll(async () => (await current(page, id)).job?.status, { timeout: 60_000 }).toBe("completed");
  await page.getByRole("button", { name: "Refresh referral", exact: true }).click();
  await expect(page.getByRole("button", { name: "Refresh referral", exact: true })).toBeEnabled();
}
async function correctMember(page: Page) {
  await reviewPane(page);
  const section = page.locator("article").filter({ has: page.getByRole("heading", { name: "Member id", exact: true }) });
  await section.getByText("Correct member id", { exact: true }).click();
  const citation = section.getByLabel("Cited observation");
  const source = citation.locator("option").filter({ hasText: /^SYN-81042 \/ referral_form\.pdf/ });
  const id = await source.getAttribute("value");
  expect(id).toBeTruthy();
  await citation.selectOption(id!);
  await reviewPane(page);
  await section.getByLabel("Correction rationale").fill("Selected the exact synthetic referral source after comparing both documents.");
  await section.getByRole("button", { name: "Save correction" }).click();
  await expect(section.getByText("Correction saved as a separate reviewer overlay.")).toBeVisible();
}
async function approve(page: Page) {
  await reviewPane(page);
  await expect(page.getByRole("button", { name: "Approve case" })).toBeEnabled();
  await page.getByLabel("Approval rationale").fill("Reviewed the synthetic source evidence and administrative completeness checks.");
  await page.getByRole("button", { name: "Approve case" }).click();
  await expect(page.getByText("Approval confirmed by the API.")).toBeVisible();
  await expect(page.locator(".wb-case-header").getByText("Ready", { exact: true })).toBeVisible();
}

test("evidence, correction, approval, replacement and historical links persist", async ({ page }) => {
  const id = await upload(page, documents);
  await complete(page, id);
  await reviewPane(page);
  const member = page.locator("article").filter({ has: page.getByRole("heading", { name: "Member id", exact: true }) });
  await member.locator(".wb-field-value").click();
  await expect(page).toHaveURL(/run_id=.*version=.*page=1.*observation=/);
  await expect(page.getByText("Verified source span", { exact: true })).toBeVisible();
  await expect(page.locator("canvas")).toBeVisible();
  await expect(page.locator(".wb-highlight").first()).toBeVisible();
  await page.getByRole("button", { name: "Zoom in", exact: true }).click();
  await expect(page.getByLabel("Zoom level")).toHaveText("125%");
  await page.getByRole("button", { name: "Rotate 90°" }).click();
  await expect(page.locator(".wb-highlight").first()).toBeVisible();
  const historicalLink = page.url();
  await correctMember(page);
  await approve(page);
  await page.reload();
  await expect(page.locator(".wb-case-header").getByText("Ready", { exact: true })).toBeVisible();
  const original = await current(page, id);
  await page.getByText("Manage documents and processing", { exact: true }).click();
  await page.getByLabel("Action", { exact: true }).selectOption(original.documents.find((document) => document.name === "service_order.pdf")!.id);
  await page.getByLabel("Synthetic PDF, PNG or JPG / up to 20 MB each").setInputFiles(path.join(fixtures, "replacement_order.pdf"));
  await page.getByRole("checkbox", { name: /Every attached document/ }).check();
  await page.getByRole("button", { name: "Replace document and process" }).click();
  await expect.poll(async () => (await current(page, id)).case.revision).toBeGreaterThan(original.case.revision);
  expect((await current(page, id)).case.status).not.toBe("Ready");
  await complete(page, id);
  await page.goto(historicalLink);
  await expect(page.getByText("Historical evidence: read-only", { exact: true })).toBeVisible();
  await expect(page.getByText("Verified source span", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Back to referrals" }).click();
  await expect(page).toHaveURL(/\?status=all&q=Synthetic$/);
});

test("browser back and forward restore the filtered queue and the evidence deep link", async ({ page }) => {
  await page.goto("/?status=all&q=Synthetic&upload=1");
  await page.getByLabel("Or choose files from your device").setInputFiles(path.join(fixtures, "referral_form.pdf"));
  await page.getByRole("checkbox", { name: /I confirm that every document/ }).check();
  await page.getByRole("button", { name: "Upload packet", exact: true }).click();
  await expect(page).toHaveURL(/\/referrals\/[^/?]+\?returnTo=/);
  const id = new URL(page.url()).pathname.split("/").at(-1)!;
  await complete(page, id);
  await reviewPane(page);
  await page.locator("article").filter({ has: page.getByRole("heading", { name: "Member id", exact: true }) }).locator(".wb-field-value").click();
  await expect(page).toHaveURL(/run_id=.*version=.*page=1.*observation=/);
  const evidence = page.url();
  await page.goBack();
  // The queue entry is restored as it was left, with the upload panel still requested.
  await expect(page).toHaveURL(/\/\?status=all&q=Synthetic&upload=1$/);
  await expect(page.locator(`a[href^="/referrals/${id}"]`).first()).toBeAttached();
  await page.goForward();
  await expect(page).toHaveURL(evidence);
  await expect(page.getByText("Verified source span", { exact: true })).toBeVisible();
});

test("missing evidence blocks direct approval; attached evidence and a cited correction resolve it", async ({ page }) => {
  const id = await upload(page, ["referral_form.pdf", "conflicting_card.pdf", "service_order.pdf"]);
  await complete(page, id);
  const blocked = await current(page, id);
  const rejected = await page.request.post(`/api/cases/${id}/approve`, { data: { expected_revision: blocked.case.revision, rationale: "Synthetic attempt before resolving blockers" } });
  expect(rejected.status()).toBe(409);
  await reviewPane(page);
  await expect(page.getByRole("button", { name: "Approve case" })).toBeDisabled();
  const member = page.locator("article").filter({ has: page.getByRole("heading", { name: "Member id", exact: true }) });
  for (const value of ["SYN-81042", "SYN-CONFLICT"]) {
    await reviewPane(page);
    await member.locator(".wb-source-button").filter({ hasText: value }).click();
    await expect(page.getByRole("region", { name: "Selected observation" })).toContainText(value);
  }
  await page.getByText("Manage documents and processing", { exact: true }).click();
  await page.getByLabel("Synthetic PDF, PNG or JPG / up to 20 MB each").setInputFiles(path.join(fixtures, "clinical_note.pdf"));
  await page.getByRole("checkbox", { name: /Every attached document/ }).check();
  await page.getByRole("button", { name: "Add documents and process" }).click();
  await expect.poll(async () => (await current(page, id)).case.revision).toBeGreaterThan(blocked.case.revision);
  await complete(page, id);
  await correctMember(page);
  await approve(page);
});

test("corrupt originals remain failed through an explicit retry", async ({ page }) => {
  const id = await upload(page, ["broken.pdf"]);
  await expect.poll(async () => (await current(page, id)).case.status).toBe("Failed");
  await page.reload();
  await page.getByText("Manage documents and processing", { exact: true }).click();
  await page.getByRole("button", { name: "Retry with a new run" }).click();
  await expect(page.getByText("Reprocessing queued. Prior approval invalidated.")).toBeVisible();
  await expect.poll(async () => (await current(page, id)).case.status).toBe("Failed");
  const failed = await current(page, id);
  expect(failed.readiness.can_approve).toBe(false);
  const trace = await page.request.get(`/api/runs/${failed.case.current_run_id}`);
  expect((await trace.json()).nodes.some((node: { status: string }) => node.status === "failed")).toBe(true);
});
