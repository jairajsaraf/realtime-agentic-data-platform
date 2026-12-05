import { test, expect, type Page } from "@playwright/test";

// 122 aircraft (the live count at baseline) with mixed callsign prefixes, registrations and empties.
const prefixes = ["UAL", "AAL", "SWA", "DAL"];
const rows = Array.from({ length: 122 }, (_, i) => ({
  icao24: `a${String(i).padStart(5, "0")}`,
  callsign: i % 11 === 0 ? "" : i % 7 === 0 ? `N${100 + i}AB` : `${prefixes[i % 4]}${100 + i}`,
  latitude: 30 + (i % 20), longitude: -110 + Math.floor(i / 20) * 2 + (i % 5) * 0.1, true_track: (i * 37) % 360,
  time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic",
}));
const frame = { snapshot_id: "6939771386946905263", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations: rows };

async function mocks(page: Page) {
  await page.route("https://tile.openstreetmap.org/**", r => r.abort());
  await page.route("https://tiles.stadiamaps.com/**", r => r.abort());
  await page.route("**/api/status", r => r.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", r => r.fulfill({ json: frame }));
}
// The baseline's scrollJS, reduced to what the counts need: overflow auto/scroll elements that actually overflow.
const scrollers = (page: Page) => page.evaluate(() => {
  const found: string[] = [];
  for (const e of document.querySelectorAll("*")) {
    const c = getComputedStyle(e);
    if ((/(auto|scroll)/.test(c.overflowY) || /(auto|scroll)/.test(c.overflow)) && e.scrollHeight > e.clientHeight) found.push(e.tagName.toLowerCase() + (e.id ? `#${e.id}` : "") + (typeof e.className === "string" && e.className ? `.${e.className.trim().split(/\s+/).join(".")}` : ""));
  }
  const d = document.documentElement;
  return { found, docScrolls: d.scrollHeight > d.clientHeight, docHeight: d.scrollHeight };
});
const load = async (page: Page, w: number, h: number) => { await mocks(page); await page.setViewportSize({ width: w, height: h }); await page.goto("/"); await expect(page.locator("#aircraft-list .group-head").first()).toBeVisible(); };
const openCard = async (page: Page) => { await expect(page.locator("#aircraft-list .group-head").first()).toHaveAttribute("aria-expanded", "true"); await page.locator("#aircraft-list [data-icao24]").first().click(); await expect(page.locator(".card")).toBeVisible(); };

test("1440x900: at most two inner scrollers and the document stays put", async ({ page }) => {
  await load(page, 1440, 900);
  const s = await scrollers(page);
  expect(s.found.length, s.found.join(", ")).toBeLessThanOrEqual(2);
  expect(s.docScrolls).toBe(false);
});

test("1100x900: the document stays put", async ({ page }) => {
  await load(page, 1100, 900);
  expect((await scrollers(page)).docScrolls).toBe(false);
  expect(await page.locator(".platform-line").evaluate(e => e.getBoundingClientRect().height)).toBe(29);
});

test("1280x720 with the card open: at most three inner scrollers", async ({ page }) => {
  await load(page, 1280, 720);
  await openCard(page);
  const s = await scrollers(page);
  expect(s.found.length, s.found.join(", ")).toBeLessThanOrEqual(3);
});

for (const [w, h] of [[1099, 900], [768, 1024], [375, 812]] as const) test(`${w}x${h}: no inner scrollers`, async ({ page }) => {
  await load(page, w, h);
  const s = await scrollers(page);
  expect(s.found, s.found.join(", ")).toEqual([]);
  test.info().annotations.push({ type: "document height", description: `${w}: ${s.docHeight}px` });
});

for (const w of [375, 390]) test(`${w}px: no horizontal overflow`, async ({ page }) => {
  await load(page, w, 812);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
