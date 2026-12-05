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
