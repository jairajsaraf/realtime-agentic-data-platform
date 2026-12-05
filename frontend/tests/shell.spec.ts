import { test, expect } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: { snapshot_id: null, mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations: [] } }));
});

test("nav has three links and marks the current page", async ({ page }) => {
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link")).toHaveCount(3);
  await expect(nav.getByRole("link", { name: "Live Map" })).toHaveAttribute("aria-current", "page");
  await expect(page).toHaveTitle("Live Map · RTDP Aviation Workspace");
});

for (const [width, height] of [[375, 812], [390, 844]]) test(`compact header fits at ${width}`, async ({ page }) => {
  await page.setViewportSize({ width, height });
  await page.goto("/");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.getByText("Menu", { exact: true }).click();
  await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link")).toHaveCount(3);
  await expect(page.getByRole("link", { name: "Source on GitHub" })).toBeVisible();
});

test("skip link moves focus to the aircraft list", async ({ page }) => {
  await page.goto("/");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to aircraft list" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#aircraft-list")).toBeFocused();
});

for (const [path, heading] of [["/observability", "Observability"], ["/how-its-built", "How It's Built"]]) test(`${path} renders`, async ({ page }) => {
  const response = await page.goto(path);
  expect(response?.status()).toBe(200);
  await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeAttached();
});
