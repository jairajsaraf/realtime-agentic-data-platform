import { test, expect } from "@playwright/test";

test("Datadog is optional and nothing loads until the switch is on", async ({ page }) => {
  const thirdParty: string[] = [];
  page.on("request", r => { if (r.url().includes("datadoghq")) thirdParty.push(r.url()); });
  await page.goto("/observability");
  await page.getByRole("switch").click();
  await expect(page.getByText("The live dashboard is not configured.", { exact: false })).toBeVisible();
  await page.getByRole("switch").click();
  await expect(page.locator("iframe")).toHaveCount(0);
  expect(thirdParty).toEqual([]);
});
