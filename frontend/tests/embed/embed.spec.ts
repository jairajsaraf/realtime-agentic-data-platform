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
