import { test, expect, type Page } from "@playwright/test";

const row = (id: string, callsign: string, lat: number, lon: number) => ({ icao24: id, callsign, latitude: lat, longitude: lon, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:03Z", source_name: "opensky_synthetic" });
// DEMO01 is the westmost, so the first fit puts it at the chart's left edge, where the card opens.
// DEMO01 also has a trail that runs west from its marker, toward the card.
const trail = [-18, -16, -14, -12].map((lon, i) => ({ ...row("f00001", "DEMO01", 45, lon), time_position: 1793275980 + i * 30, last_contact: 1793275980 + i * 30 }));
const observations = [...trail, row("f00001", "DEMO01", 45, -10), row("f00002", "DEMO02", 50, 10), row("f00003", "DEMO03", 40, 12)];
async function load(page: Page, w: number, h: number) {
  await page.route("https://tile.openstreetmap.org/**", r => r.abort());
  await page.route("https://tiles.stadiamaps.com/**", r => r.abort());
  await page.route("**/api/status", r => r.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", r => r.fulfill({ json: { snapshot_id: "1", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations } }));
  await page.setViewportSize({ width: w, height: h });
  await page.goto("/");
  await expect(page.locator(".aircraft-marker").first()).toBeVisible();
}
const selectFromList = async (page: Page) => { const closed = page.locator("#aircraft-list .group-head[aria-expanded=false]"); while (await closed.count()) await closed.first().click(); await page.locator('#aircraft-list [data-icao24="f00001"]').click(); await expect(page.locator(".card")).toBeVisible(); };

test("desktop: the selected marker is not under the card", async ({ page }) => {
  await load(page, 1440, 900);
  await selectFromList(page);
  await expect(async () => {
    const m = await page.locator('.aircraft-marker[title="DEMO01"] svg').boundingBox(), c = await page.locator(".card").boundingBox();
    const clear = m!.x + m!.width <= c!.x || m!.x >= c!.x + c!.width || m!.y + m!.height <= c!.y || m!.y >= c!.y + c!.height;
    expect(clear).toBe(true);
  }).toPass();
});

for (const [w, h] of [[1440, 900], [1100, 800]]) test(`${w}x${h}: no point of the selected trail is under the card`, async ({ page }) => {
  await load(page, w, h);
  await selectFromList(page);
  await expect(async () => {
    const c = (await page.locator(".card").boundingBox())!, r = await page.locator("path.trail").evaluateAll(els => els.flatMap(e => { const p = e as SVGPathElement, m = p.getScreenCTM()!, n = p.getTotalLength(); return Array.from({ length: 21 }, (_, i) => { const q = p.getPointAtLength(n * i / 20); return [q.x * m.a + m.e, q.y * m.d + m.f]; }); }));
    expect(r.length).toBeGreaterThan(0);
    for (const [x, y] of r) expect(x < c.x || x > c.x + c.width || y < c.y || y > c.y + c.height, `trail point ${x},${y} under card`).toBe(true);
  }).toPass();
});

test("1100x800: the marker is still clear of the card after toggling Explore", async ({ page }) => {
  await load(page, 1100, 800);
  await selectFromList(page);
  await page.getByRole("button", { name: "Explore map" }).click();
  await page.getByRole("button", { name: "Back to console" }).click();
  await expect(async () => {
    const m = (await page.locator('.aircraft-marker[title="DEMO01"] svg').boundingBox())!, c = (await page.locator(".card").boundingBox())!;
    expect(m.x + m.width <= c.x || m.x >= c.x + c.width || m.y + m.height <= c.y || m.y >= c.y + c.height).toBe(true);
  }).toPass();
});

test("narrow: the sticky header does not cover the card heading", async ({ page }) => {
  await load(page, 375, 700);
  await selectFromList(page);
  await expect(async () => {
    const h = await page.locator("#card-title").boundingBox(), top = await page.locator(".topbar").boundingBox();
    expect(h!.y).toBeGreaterThanOrEqual(top!.y + top!.height);
    expect(h!.y + h!.height).toBeLessThanOrEqual(700);
  }).toPass();
});

test("a fleet with only non-airline callsigns has one All Callsigns group", async ({ page }) => {
  await load(page, 1440, 900);
  await expect(page.locator("#aircraft-list .group-head")).toHaveCount(1);
  await expect(page.locator("#aircraft-list .group-head")).toContainText("All Callsigns");
  await page.getByLabel("Find callsign or ICAO24").fill("DEMO0");
  await expect(page.locator("#aircraft-list .group-head")).toContainText("All Callsigns");
});
