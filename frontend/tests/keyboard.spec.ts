import { test, expect, type Page } from "@playwright/test";

const row = (icao24: string, callsign: string, latitude: number, longitude: number) => ({ icao24, callsign, latitude, longitude, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic" });
const frame = (observations: unknown[]) => ({ snapshot_id: "6939771386946905263", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations });
const two = [row("a00001", "UAL1", 50.1, 3.1), row("a00003", "AAL1", 50.3, 3.5)];

async function mocks(page: Page, frames: unknown[][] = [two]) {
  let n = 0;
  await page.route("https://tile.openstreetmap.org/**", r => r.abort());
  await page.route("https://tiles.stadiamaps.com/**", r => r.abort());
  await page.route("**/api/status", r => r.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", r => r.fulfill({ json: frame(frames[Math.min(n++, frames.length - 1)]) }));
}

test.describe("a poll that removes the focused control", () => {
  test("keeps focus in the list when the focused group header goes away", async ({ page }) => {
    await mocks(page, [two, [two[1]]]);
    await page.clock.install();
    await page.goto("/");
    const ual = page.locator("#aircraft-list .group-head", { hasText: "UAL" });
    await ual.focus();
    await expect(ual).toBeFocused();
    await page.clock.fastForward(31000);
    await expect(ual).toHaveCount(0);
    await expect(page.locator("#aircraft-list")).toBeFocused();
  });
  test("keeps focus in the list when the search input goes away", async ({ page }) => {
    await mocks(page, [two, []]);
    await page.clock.install();
    await page.goto("/");
    const find = page.getByLabel("Find callsign or ICAO24");
    await find.focus();
    await page.clock.fastForward(31000);
    await expect(find).toHaveCount(0);
    await expect(page.locator("#aircraft-list")).toBeFocused();
  });
});

const three = [row("a00001", "UAL1", 50.1, 3.1), row("a00002", "UAL2", 50.2, 3.3), row("a00003", "AAL1", 50.3, 3.5)];
const label = (page: Page) => page.evaluate(() => { const e = document.activeElement as HTMLElement; return `${e.classList.contains("aircraft-marker") ? "MARKER:" : ""}${(e.getAttribute("aria-label") || e.id || e.textContent || e.tagName).trim()}`; });

test("tab order on / follows the page from the skip link to the composer", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  await mocks(page, [three]);
  await page.goto("/");
  await expect(page.locator("#aircraft-list .group-head").first()).toBeVisible();
  await expect(page.locator("#aircraft-list .group-head").first()).toHaveAttribute("aria-expanded", "true"); // UAL is the largest group, open by default, so its rows are tabbable
  await page.getByRole("link", { name: "Skip to aircraft list" }).focus();
  const seen: string[] = [await label(page)];
  for (let i = 0; i < 40; i++) { await page.keyboard.press("Tab"); const l = await label(page); seen.push(l); if (l === "question") break; }
  expect(seen.some(l => l.startsWith("MARKER:"))).toBe(false);
  const at = (needle: RegExp) => { const i = seen.findIndex(l => needle.test(l)); expect(i, `${needle} in ${seen.join(" > ")}`).toBeGreaterThanOrEqual(0); return i; };
  const order = [/Skip to aircraft list/, /Live Map/, /Observability/, /How It's Built/, /Dark mode/, /Source on GitHub/, /^INPUT$/, /United Airlines/, /^UAL1, /, /^UAL2, /, /American Airlines/, /Explore map/, /^question$/].map(at);
  expect(order).toEqual([...order].sort((a, b) => a - b));
  expect(seen[0]).toBe("Skip to aircraft list");
});

test("the summary's own link sits after the topbar nav and before the first control in the content", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  await mocks(page, [three]);
  await page.goto("/");
  const link = page.locator(".platform-line").getByRole("link", { name: "How It's Built" });
  await link.focus();
  await expect(link).toBeFocused();
  const nav = await page.evaluate(() => { const els = [...document.querySelectorAll("a[href],button,input,select,textarea,[tabindex]")].filter(e => e.getAttribute("tabindex") !== "-1"); return [els.indexOf(document.querySelector(".topbar a[href='/how-its-built']")!), els.indexOf(document.querySelector(".platform-line a")!), els.indexOf(document.querySelector("#content a,#content button,#content input,#content [tabindex='0']")!)]; });
  expect(nav[0]).toBeGreaterThanOrEqual(0);
  expect(nav[0]).toBeLessThan(nav[1]);
  expect(nav[1]).toBeLessThan(nav[2]);
});

test("the skip link moves focus to the aircraft list", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await expect(page.locator("#aircraft-list")).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to aircraft list" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#aircraft-list")).toBeFocused();
});

for (const path of ["/observability", "/how-its-built"]) test(`the skip link on ${path} reaches a focusable main`, async ({ page }) => {
  await mocks(page);
  await page.goto(path);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("main#content")).toBeFocused();
  await expect(page.locator("main#content")).toHaveCSS("outline-style", "none");
});

test("Explore select keeps focus on the picker; Escape leaves Explore and focuses Explore map", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Explore map" }).click();
  const picker = page.getByLabel("Select aircraft");
  await expect(picker).toBeVisible();
  await picker.focus();
  await picker.selectOption({ index: 1 });
  await expect(page.locator(".card")).toBeVisible();
  await expect(picker).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Explore map" })).toBeFocused();
});

test("at 375 the skip link lands the aircraft list just below the sticky bar", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 700 });
  await mocks(page);
  await page.goto("/");
  await expect(page.locator("#aircraft-list")).toBeVisible();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(async () => {
    const bar = (await page.locator(".topbar").boundingBox())!, list = (await page.locator("#aircraft-list").boundingBox())!;
    expect(bar.height).toBe(57);
    expect(list.y).toBeGreaterThanOrEqual(bar.y + bar.height);
    expect(list.y).toBeLessThanOrEqual(bar.y + bar.height + 20);
  }).toPass();
});
