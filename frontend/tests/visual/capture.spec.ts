import { test, type Page } from "@playwright/test";

// Writes full-page PNGs to test-results/visual (gitignored). No baselines, no toHaveScreenshot.
const routes = [["/", "home"], ["/observability", "observability"], ["/how-its-built", "how"]] as const;
const widths = [375, 390, 768, 1099, 1100, 1440];
const modes = ["light", "dark"] as const;
const shot = (page: Page, name: string) => page.screenshot({ path: `test-results/visual/${name}.png`, fullPage: true });

for (const [path, slug] of routes) for (const width of widths) for (const mode of modes) {
  test(`${slug} ${width} ${mode}`, async ({ page }) => {
    await page.setViewportSize({ width, height: width < 768 ? 812 : 900 });
    await page.emulateMedia({ colorScheme: mode });
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    await shot(page, `${slug}-${width}-${mode}`);
    if (path === "/") {
      const group = page.locator("#aircraft-list .group-head").first();
      await group.waitFor();
      if ((await group.getAttribute("aria-expanded")) === "false") await group.click();
      await page.locator("#aircraft-list [data-icao24]").first().click();
      await page.locator(".card").waitFor();
      await shot(page, `${slug}-${width}-${mode}-card`);
    }
  });
}
