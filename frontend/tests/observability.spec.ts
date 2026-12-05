import { test, expect, type Page } from "@playwright/test";

const obs = (i: number) => ({ icao24: `a${String(i).padStart(5, "0")}`, callsign: `UAL${i}`, latitude: 40, longitude: -100, true_track: 90, time_position: 1000 + i, last_contact: 1000 + i, event_time: "2026-10-29T12:00:00Z", ingest_time: "2026-10-29T12:00:00Z", source_name: "synthetic" });

async function mock(page: Page, n = 1, calls = { status: 0, map: 0 }) {
  await page.route("**/api/status", r => { calls.status++; return r.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }); });
  await page.route("**/api/map", r => { calls.map++; return r.fulfill({ json: { snapshot_id: "6939771386946905263", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations: Array.from({ length: n }, (_, i) => obs(i)) } }); });
  return calls;
}

test("one read each, no polling", async ({ page }) => {
  await page.clock.install();
  const calls = await mock(page);
  await page.goto("/observability");
  await expect(page.getByText("6939771386946905263")).toBeVisible();
  const n = calls.map;
  expect(calls.status).toBe(n);
  await page.clock.fastForward(120000);
  expect(calls).toEqual({ status: n, map: n });
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect.poll(() => calls.map).toBe(n + 1);
  expect(calls.status).toBe(n + 1);
});

test("a failed status read shows one alert and no stale status", async ({ page }) => {
  await page.route("**/api/status", r => r.fulfill({ status: 503, json: { detail: "down" } }));
  await page.route("**/api/map", r => r.fulfill({ json: { snapshot_id: "1", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations: [obs(0)] } }));
  await page.goto("/observability");
  await expect(page.getByRole("region", { name: "Data Window" })).toBeVisible();
  await expect(page.locator(".error[role=alert]")).toHaveCount(1);
  await expect(page.getByRole("region", { name: "Backend Status" }).locator("dd")).toHaveCount(0);
});

test("status and window shown", async ({ page }) => {
  await mock(page);
  await page.goto("/observability");
  const win = page.getByRole("region", { name: "Data Window" });
  await expect(win.getByText("Synthetic data")).toBeVisible();
  await expect(win.getByText("6939771386946905263")).toBeVisible();
  await expect(win.getByText("2026-10-29 12:00 UTC")).toBeVisible();
  await expect(win.locator("dd").nth(5)).toHaveText("1");
  await expect(page.getByRole("region", { name: "Backend Status" }).getByText("ready")).toBeVisible();
});

test("latest observations capped at 12", async ({ page }) => {
  await mock(page, 20);
  await page.goto("/observability");
  await expect(page.locator(".feed-table tbody tr")).toHaveCount(12);
  await expect(page.getByText("12 of 20")).toBeVisible();
});

test("Datadog is optional and nothing loads until the switch is on", async ({ page }) => {
  const thirdParty: string[] = [];
  page.on("request", r => { if (r.url().includes("datadoghq")) thirdParty.push(r.url()); });
  await mock(page);
  await page.goto("/observability");
  expect(thirdParty).toEqual([]);
  await page.getByRole("switch").click();
  await expect(page.getByText("The live dashboard is not configured.", { exact: false })).toBeVisible();
  await page.getByRole("switch").click();
  await expect(page.locator("iframe")).toHaveCount(0);
  expect(thirdParty).toEqual([]);
});

test("skip link moves focus to the page content", async ({ page }) => {
  await mock(page);
  await page.goto("/observability");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#content")).toBeFocused();
});

test("no horizontal overflow at 375px", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await mock(page, 12);
  await page.goto("/observability");
  await expect(page.locator(".feed-table tbody tr")).toHaveCount(12);
  const [sw, cw] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  console.log(`375px scrollWidth=${sw} clientWidth=${cw}`);
  expect(sw).toBeLessThanOrEqual(cw);
});
