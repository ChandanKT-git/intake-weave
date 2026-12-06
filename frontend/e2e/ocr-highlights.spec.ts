import { test, expect, type Page } from "@playwright/test";
import path from "node:path";
import type { CaseDetail } from "../src/lib/workbench-evidence";

const root = path.resolve(__dirname, "../..");
const scan = path.join(root, "data/synthetic_packets/case-0005/clinical_note.png");

test.skip(
  process.env.INTAKE_REAL_MODEL_E2E !== "1",
  "Opt-in real-model browser acceptance; run make models-serve, models-verify and make dev first",
);

async function current(page: Page, id: string): Promise<CaseDetail> {
  const response = await page.request.get(`/api/cases/${id}`);
  expect(response.ok()).toBeTruthy();
  return response.json();
}

async function expectHighlightsInsidePage(page: Page) {
  const highlights = page.locator(".wb-highlight");
  await expect(highlights.first()).toBeVisible();
  const count = await highlights.count();
  expect(count).toBeGreaterThan(0);
  for (let index = 0; index < count; index += 1) {
    const box = await highlights.nth(index).boundingBox();
    const frame = await page.locator(".wb-page").boundingBox();
    expect(box && frame).toBeTruthy();
    expect(box!.x).toBeGreaterThanOrEqual(frame!.x - 2);
    expect(box!.y).toBeGreaterThanOrEqual(frame!.y - 2);
    expect(box!.x + box!.width).toBeLessThanOrEqual(frame!.x + frame!.width + 2);
    expect(box!.y + box!.height).toBeLessThanOrEqual(frame!.y + frame!.height + 2);
  }
}

test("real OCR evidence keeps its validated highlight aligned across zoom levels", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "Real-model OCR acceptance runs once, on desktop");
  test.setTimeout(420_000);
  await page.goto("/?upload=1");
  await page.getByLabel("Or choose files from your device").setInputFiles(scan);
  await page.getByRole("checkbox", { name: /I confirm that every document/ }).check();
  await page.getByLabel("Configuration").selectOption("improved");
  await page.getByRole("button", { name: "Upload packet", exact: true }).click();
  await expect(page).toHaveURL(/\/referrals\/[^/?]+/);
  const id = new URL(page.url()).pathname.split("/").at(-1)!;

  await expect
    .poll(async () => (await current(page, id)).job?.status, { timeout: 300_000 })
    .toBe("completed");
  const detail = await current(page, id);
  const observation = detail.result?.observations.find(
    (candidate) => candidate.evidence.boxes && candidate.evidence.boxes.length > 0,
  );
  expect(observation, "Expected at least one OCR observation with validated boxes").toBeTruthy();
  const query = new URLSearchParams({
    run_id: detail.case.current_run_id!,
    version: observation!.evidence.document_version_id,
    page: String(observation!.evidence.page_number),
    observation: observation!.id,
  });
  await page.goto(`/referrals/${id}?${query}`);
  await expect(page.getByText("Validated source region outlined")).toBeVisible();
  await expectHighlightsInsidePage(page);

  await page.getByRole("button", { name: "Zoom in" }).click();
  await page.getByRole("button", { name: "Zoom in" }).click();
  await expect(page.getByLabel("Zoom level")).toHaveText("150%");
  await expectHighlightsInsidePage(page);

  await page.getByRole("button", { name: "Fit width" }).click();
  await expect(page.getByLabel("Zoom level")).toHaveText("100%");
  await expectHighlightsInsidePage(page);
});
