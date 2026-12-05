import { test, expect, type Page } from "@playwright/test";

const row = (icao24: string, callsign: string, latitude: number, longitude: number) => ({ icao24, callsign, latitude, longitude, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic" });
const frame = (observations: unknown[]) => ({ snapshot_id: "6939771386946905263", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations });
const demo03 = row("f00003", "DEMO03", 50.8, 3.6), demo04 = row("f00004", "DEMO04", 50.9, 3.9);

async function mocks(page: Page, observations: unknown[] = [demo03, demo04], opts: { osm?: boolean; stadia?: "abort" | "none" } = {}) {
  if (!opts.osm) await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  if (opts.stadia !== "none") await page.route("https://tiles.stadiamaps.com/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(observations) }));
}

test("one zoom control at 1280, also while exploring", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Zoom in" })).toHaveCount(1);
  await page.getByRole("button", { name: "Explore map" }).click();
  await expect(page.getByRole("button", { name: "Zoom in" })).toHaveCount(1);
});

test("no zoom control on a narrow screen until exploring", async ({ page }) => {
  await mocks(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.locator(".aircraft-marker").first()).toBeAttached();
  await expect(page.getByRole("button", { name: "Zoom in" })).toHaveCount(0);
  await page.getByRole("button", { name: "Explore map" }).click();
  await expect(page.getByRole("button", { name: "Zoom in" })).toHaveCount(1);
});

test("Enter on a focused marker selects in Explore", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Explore map" }).click();
  await page.locator('.aircraft-marker[title="DEMO03"]').focus();
  await page.keyboard.press("Enter");
  await expect(page.locator(".card")).toBeVisible();
});

test("callsign markup is text", async ({ page }) => {
  await mocks(page, [row("f0000b", "<b>X</b>", 50.8, 3.6)]);
  await page.goto("/");
  await page.locator(".aircraft-marker").click();
  await expect(page.locator(".aircraft-marker .tag")).toContainText("<b>X</b>");
  await expect(page.locator(".aircraft-marker b")).toHaveCount(0);
});

test("overlapping aircraft stay reachable from the list", async ({ page }) => {
  await mocks(page, [row("f00003", "DEMO03", 50.8, 3.6), row("f00004", "DEMO04", 50.8, 3.6)]);
  await page.goto("/");
  await expect(page.locator(".aircraft-marker")).toHaveCount(2);
  await page.locator(".aircraft-marker").last().click();
  await expect(page.locator(".card")).toBeVisible();
  for (const id of ["f00003", "f00004"]) {
    await page.locator(`#aircraft-list [data-icao24="${id}"]`).click();
    await expect(page.locator(".card")).toContainText(id);
  }
});

test("markers sit at their coordinates and the picker centres the map", async ({ page }) => {
  await mocks(page, [row("a", "AAA1", 50.8, 3.6), row("b", "BBB1", 40, -5), row("c", "CCC1", 45, 0)]);
  await page.goto("/");
  const centre = async (t: string) => { const b = (await page.locator(`.aircraft-marker[title="${t}"]`).boundingBox())!; return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; };
  const a = await centre("AAA1"), b = await centre("BBB1"), c = await centre("CCC1");
  expect(b.x).toBeLessThan(c.x); expect(c.x).toBeLessThan(a.x);
  expect(a.y).toBeLessThan(c.y); expect(c.y).toBeLessThan(b.y);
  await page.getByRole("button", { name: "Explore map" }).click();
  await page.getByLabel("Select aircraft").selectOption("b");
  await expect.poll(async () => {
    const m = (await page.locator('.aircraft-marker[title="BBB1"]').boundingBox())!, r = (await page.locator(".flight-map").boundingBox())!;
    return Math.max(Math.abs(m.x + m.width / 2 - (r.x + r.width / 2)), Math.abs(m.y + m.height / 2 - (r.y + r.height / 2)));
  }).toBeLessThan(2);
});

test("no trail without a selection, dashed trail with one", async ({ page }) => {
  await mocks(page, [row("a", "AAA1", 50, 3), { ...row("a", "AAA1", 50.1, 3.1), time_position: 1793276110, last_contact: 1793276110 }]);
  await page.goto("/");
  await expect(page.locator(".aircraft-marker")).toBeAttached();
  await expect(page.locator("path.trail")).toHaveCount(0);
  await page.locator('#aircraft-list [data-icao24="a"]').click();
  await expect(page.locator("path.trail")).toHaveCount(1);
});
