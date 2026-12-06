import AxeBuilder from "@axe-core/playwright";
import { chromium, test, expect } from "@playwright/test";
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { CaseDetail } from "../src/lib/workbench-evidence";

let caseId: string;
const packet = path.resolve(__dirname, "../../data/synthetic_packets/case-0001");

test.beforeAll(async ({ request }) => {
  const form = new FormData();
  for (const name of readdirSync(packet).filter((name) => /\.(pdf|png|jpg)$/i.test(name))) {
    form.append("files", new Blob([readFileSync(path.join(packet, name))]), name);
  }
  form.append("synthetic_only", "true");
  form.append("configuration", "baseline");
  const response = await request.post("/api/cases", { multipart: form });
  expect(response.ok()).toBeTruthy();
  caseId = (await response.json()).id;
  await expect.poll(async () => {
    const detail: CaseDetail = await (await request.get(`/api/cases/${caseId}`)).json();
    return detail.job?.status;
  }, { timeout: 60_000 }).toBe("completed");
});

test("routes retain accessible content and fit supported widths", async ({ page }, testInfo) => {
  test.setTimeout(300_000);
  const widths = testInfo.project.name === "desktop" ? [1920, 1440, 1280, 1024, 820, 768] : [390, 375, 320];
  const routes = ["/", "/referrals/new", `/referrals/${caseId}`, "/policies", "/traces", "/evaluations", "/failures"];
  await page.emulateMedia({ reducedMotion: "reduce" });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  for (const route of routes) {
    await page.goto(route);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.locator("main [aria-busy=true]")).toHaveCount(0);
    await page.evaluate(() => document.fonts.ready);
    for (const width of widths) {
      await page.setViewportSize({ width, height: 900 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await expect(page.getByText("Synthetic workspace", { exact: true })).toBeVisible();
      if (width === 1440 || width === 390 || width === 320) {
        const scan = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
        expect(scan.violations.map(({ id, nodes }) => ({ id, targets: nodes.map((node) => node.target) }))).toEqual([]);
        await page.screenshot({ path: testInfo.outputPath(`${route.replaceAll("/", "_") || "queue"}-${width}.png`), fullPage: true });
      }
    }
  }
  expect(errors).toEqual([]);
});

test("keyboard upload focus, validation and dismissal are reversible", async ({ page }) => {
  await page.goto("/");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main-content")).toBeFocused();
  const trigger = page.locator("[data-upload-trigger]");
  await trigger.focus();
  await page.keyboard.press("Enter");
  const picker = page.getByLabel("Or choose files from your device");
  await expect(picker).toBeFocused();
  const submit = page.getByRole("button", { name: "Upload packet", exact: true });
  await submit.focus();
  await page.keyboard.press("Enter");
  await expect(picker).toBeFocused();
  await expect(page.getByText("Choose at least one document for this packet.")).toBeVisible();
  const focusedStyle = await picker.evaluate((element) => {
    const style = getComputedStyle(element);
    return { outline: style.outlineStyle, width: Number.parseFloat(style.outlineWidth) };
  });
  expect(focusedStyle.outline).not.toBe("none");
  expect(focusedStyle.width).toBeGreaterThanOrEqual(2);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(trigger).toBeFocused();
});

test("keyboard evidence selection preserves its immutable link and mobile return focus", async ({ page }, testInfo) => {
  await page.goto(`/referrals/${caseId}`);
  const member = page.locator("article").filter({ has: page.getByRole("heading", { name: "Member id", exact: true }) });
  const source = member.locator(".wb-field-value");
  await source.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/run_id=.*version=.*page=1.*observation=.*pane=evidence/);
  await expect(page.getByText("Verified source span", { exact: true })).toBeVisible();
  if (testInfo.project.name === "mobile") {
    await expect(page.locator("#evidence-heading")).toBeFocused();
    const back = page.getByRole("button", { name: "Return to review" });
    await back.focus();
    await page.keyboard.press("Enter");
    await expect(source).toBeFocused();
    await expect(page).toHaveURL(/observation=.*pane=review/);
    const pinned = page.url();
    await page.reload();
    await expect(source).toBeVisible();
    await expect(page).toHaveURL(pinned);
  }
});

test("landscape, doubled text and desktop browser zoom retain reachable controls", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await page.goto("/?upload=1");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.addStyleTag({ content: "html { font-size: 200%; }" });
  const submit = page.getByRole("button", { name: "Upload packet", exact: true });
  await submit.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Or choose files from your device")).toBeFocused();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);

  if (testInfo.project.name === "desktop") {
    const context = await chromium.launchPersistentContext("", {
      channel: "chrome", headless: true, viewport: null, args: ["--window-size=1440,900"],
    });
    try {
      const zoomed = context.pages()[0];
      await zoomed.goto("chrome://settings/appearance");
      await zoomed.evaluate(() => new Promise<void>((resolve) => {
        const browserSettings = (window as unknown as {
          chrome: { settingsPrivate: { setDefaultZoom: (zoom: number, callback: () => void) => void } };
        }).chrome.settingsPrivate;
        browserSettings.setDefaultZoom(2, resolve);
      }));
      const base = new URL(page.url()).origin;
      for (const route of ["/", "/referrals/new", `/referrals/${caseId}`, "/policies", "/traces", "/evaluations", "/failures"]) {
        await zoomed.goto(`${base}${route}`);
        await expect(zoomed.getByRole("heading", { level: 1 })).toBeVisible();
        await expect(zoomed.locator("main [aria-busy=true]")).toHaveCount(0);
        await expect.poll(() => zoomed.evaluate(() => ({
          width: innerWidth, scale: devicePixelRatio,
          fits: document.documentElement.scrollWidth <= innerWidth,
        }))).toEqual({ width: 720, scale: 2, fits: true });
      }
      await zoomed.goto(`${base}/?upload=1`);
      const upload = zoomed.getByRole("button", { name: "Upload packet", exact: true });
      await upload.focus();
      await zoomed.keyboard.press("Enter");
      await expect(zoomed.getByLabel("Or choose files from your device")).toBeFocused();
      const capture = await context.newCDPSession(zoomed);
      writeFileSync(testInfo.outputPath("upload-browser-zoom-200.png"), Buffer.from((await capture.send("Page.captureScreenshot")).data, "base64"));
      await zoomed.keyboard.press("Escape");
      await expect(zoomed.getByRole("dialog")).toHaveCount(0);
      await zoomed.goto(`${base}/referrals/${caseId}`);
      const member = zoomed.locator("article").filter({ has: zoomed.getByRole("heading", { name: "Member id", exact: true }) });
      const source = member.locator(".wb-field-value");
      await source.click();
      await expect(zoomed.getByText("Verified source span", { exact: true })).toBeVisible();
      await zoomed.getByRole("button", { name: "Return to review" }).click();
      await expect(source).toBeFocused();
      await expect(source).toBeInViewport();
      writeFileSync(testInfo.outputPath("review-browser-zoom-200.png"), Buffer.from((await capture.send("Page.captureScreenshot")).data, "base64"));
    } finally {
      await context.close();
    }
  }
});

test("failed upload retains selected files and acknowledgement", async ({ page }) => {
  await page.goto("/?upload=1");
  const name = readdirSync(packet).find((name) => name.endsWith(".pdf"))!;
  await page.getByLabel("Or choose files from your device").setInputFiles(path.join(packet, name));
  const acknowledgement = page.getByRole("checkbox", { name: /I confirm that every document/ });
  await acknowledgement.check();
  await page.route("**/api/cases", (route) => route.request().method() === "POST" ? route.abort("connectionfailed") : route.continue());
  await page.getByRole("button", { name: "Upload packet", exact: true }).click();
  await expect(page.getByText("The upload wasn’t confirmed.")).toBeVisible();
  await expect(page.getByRole("list", { name: "Selected documents" })).toContainText(name);
  await expect(acknowledgement).toBeChecked();
  await expect(page.getByRole("button", { name: "Upload packet", exact: true })).toBeEnabled();
  await page.unroute("**/api/cases");
});
