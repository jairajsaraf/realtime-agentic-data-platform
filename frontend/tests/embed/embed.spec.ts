import { test, expect } from "@playwright/test";

test("the Datadog iframe stays unloaded until the visitor switches to it", async ({ page }) => {
  const requested: string[] = [];
  await page.route("https://app.datadoghq.com/**", r => { requested.push(r.request().url()); return r.abort(); });
  await page.route("**/api/status", r => r.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", r => r.fulfill({ json: { snapshot_id: "1", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations: [] } }));
  await page.goto("/observability");
  const toggle = page.getByRole("switch", { name: "Show system observability" });
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await expect(page.locator("iframe")).toHaveCount(0);
  await page.waitForTimeout(500);
  expect(requested).toEqual([]);
  await toggle.click();
  const frame = page.locator("iframe[title='RTDP live Datadog dashboard']");
  await expect(frame).toHaveAttribute("src", "https://app.datadoghq.com/embed/fake-dashboard");
  await expect(page.getByText("The live dashboard is not configured.")).toHaveCount(0);
});

test("after 10 seconds without the dashboard a note explains why", async ({ page }) => {
  await page.clock.install();
  await page.route("https://app.datadoghq.com/**", r => r.abort());
  await page.route("**/api/status", r => r.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", r => r.fulfill({ json: { snapshot_id: "1", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations: [] } }));
  await page.goto("/observability");
  await page.getByRole("switch", { name: "Show system observability" }).click();
  const note = page.getByText("If the dashboard has not appeared, it may be blocked, expired, or unsupported by this browser.");
  await expect(page.locator("iframe")).toHaveCount(1);
  await expect(note).toHaveCount(0);
  await page.clock.fastForward(10000);
  await expect(note).toBeVisible();
});
