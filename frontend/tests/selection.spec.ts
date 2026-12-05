import { test, expect, type Page } from "@playwright/test";

const row = (icao24: string, callsign: string, latitude: number, longitude: number) => ({ icao24, callsign, latitude, longitude, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic" });
const frame = (observations: unknown[]) => ({ snapshot_id: "6939771386946905263", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations });
const demo03 = row("f00003", "DEMO03", 50.8, 3.6), demo04 = row("f00004", "DEMO04", 50.9, 3.9);

async function mocks(page: Page, observations = [demo03, demo04]) {
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(observations) }));
}

test("nothing selected on load", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await expect(page.locator('.aircraft-marker[title="DEMO03"]')).toBeAttached();
  await expect(page.locator(".card")).toHaveCount(0);
  await expect(page.locator(".aircraft-marker.selected")).toHaveCount(0);
});

test("list selection opens the card and keeps focus", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  const item = page.locator('[data-icao24="f00003"]');
  await item.click();
  await expect(page.locator(".card")).toBeVisible();
  await expect(item).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.locator(".card")).toHaveCount(0);
  await expect(item).toBeFocused();
});

test("map tap focuses the card heading", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.locator('.aircraft-marker[title="DEMO03"]').click();
  await expect(page.locator("#card-title")).toBeFocused();
  await page.getByRole("button", { name: "Close" }).click();
  await expect(page.locator('[data-icao24="f00003"]')).toBeFocused();
});

test("aircraft leaving the frame closes its card", async ({ page }) => {
  let reads = 0;
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(reads++ === 0 ? [demo03] : [row("f00009", "DEMO09", 40, -5)]) }));
  await page.clock.install();
  await page.goto("/");
  await page.locator('.aircraft-marker[title="DEMO03"]').click();
  await expect(page.locator(".card")).toBeVisible();
  await page.clock.fastForward(31000);
  await expect(page.locator(".card")).toHaveCount(0);
  await expect(page.locator("#aircraft-list")).toBeFocused();
});

test("Explore map lives in the map strip at 390 px", async ({ page }) => {
  await mocks(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.locator(".chart-strip").getByRole("button", { name: "Explore map" })).toBeVisible();
});

test("three columns at 1100, stacked at 1099", async ({ page }) => {
  await mocks(page);
  const boxes = async () => ({
    list: (await page.locator("#aircraft-list").boundingBox())!,
    map: (await page.locator(".flight-map").boundingBox())!,
    agent: (await page.locator("#agent").boundingBox())!,
  });
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.goto("/");
  let b = await boxes();
  expect(Math.abs(b.list.y - b.map.y)).toBeLessThan(2);
  expect(Math.abs(b.agent.y - b.map.y)).toBeLessThan(2);
  await page.setViewportSize({ width: 1099, height: 900 });
  b = await boxes();
  expect(b.list.y).toBeGreaterThan(b.map.y + b.map.height - 1);
  expect(b.agent.y).toBeGreaterThan(b.list.y + b.list.height - 1);
});

test("a poll does not pull the page back to the card at 390 px", async ({ page }) => {
  await mocks(page);
  await page.clock.install();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.locator('[data-icao24="f00003"]').click();
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  const before = await page.evaluate(() => window.scrollY);
  await page.clock.fastForward(16000);
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => window.scrollY)).toBe(before);
});

test("the card does not cover the Explore select", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Explore map" }).click();
  await page.getByLabel("Select aircraft").selectOption("f00003");
  await expect(page.locator(".card")).toBeVisible();
  await page.getByLabel("Select aircraft").click({ trial: true });
});

test("a selected list row removed by a poll hands focus to the list", async ({ page }) => {
  let reads = 0;
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(reads++ === 0 ? [demo03] : [row("f00009", "DEMO09", 40, -5)]) }));
  await page.clock.install();
  await page.goto("/");
  await page.locator('[data-icao24="f00003"]').click();
  await expect(page.locator(".card")).toBeVisible();
  await page.clock.fastForward(31000);
  await expect(page.locator(".card")).toHaveCount(0);
  await expect(page.locator("#aircraft-list")).toBeFocused();
});

test("closing a card opened from the Explore select returns focus to the select", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Explore map" }).first().click();
  const select = page.locator(".aircraft-select select");
  await select.selectOption("f00003");
  await expect(page.locator(".card")).toBeVisible();
  await page.getByRole("button", { name: "Close" }).click();
  await expect(page.locator(".card")).toHaveCount(0);
  await expect(select).toBeFocused();
});

test("in Explore, closing a map-tapped card does not leave focus on the page", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Explore map" }).first().click();
  await page.locator('.aircraft-marker[title="DEMO03"]').click();
  await page.getByRole("button", { name: "Close" }).click();
  await expect(page.locator(".card")).toHaveCount(0);
  await expect(page.locator('[data-icao24="f00003"]')).toBeFocused();
});

test("in Explore, a poll that drops the focused aircraft keeps focus in the page", async ({ page }) => {
  let drop = false;
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(drop ? [row("f00009", "DEMO09", 40, -5)] : [demo03]) }));
  await page.clock.install();
  await page.goto("/");
  await page.getByRole("button", { name: "Explore map" }).first().click();
  await page.locator('[data-icao24="f00003"]').click();
  drop = true;
  await page.clock.fastForward(31000);
  await expect(page.locator(".card")).toHaveCount(0);
  await expect(page.locator("#aircraft-list")).toBeFocused();
});
