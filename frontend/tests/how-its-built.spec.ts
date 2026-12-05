import { expect, test } from "@playwright/test";
import { pipeline, platformFacts } from "../lib/site-content";
test("lists every step and fact, links out, makes no API call", async ({ page }) => {
    const api: string[] = [];
    page.on("request", (r) => { if (new URL(r.url()).pathname.startsWith("/api/")) api.push(r.url()); });
    await page.goto("/how-its-built");
    await expect(page.getByRole("heading", { level: 1, name: "How It's Built" })).toHaveCount(1);
    await expect(page.getByRole("heading", { level: 2 })).toHaveText(["Build Steps", "Platform Facts"]);
    for (const { step, fact } of pipeline) {
        await expect(page.locator(".build strong", { hasText: step })).toBeVisible();
        await expect(page.locator(".build").getByText(fact, { exact: true })).toBeVisible();
    }
    for (const { title, text } of platformFacts) {
        await expect(page.locator("section[aria-labelledby=facts-title] strong", { hasText: title })).toBeVisible();
        await expect(page.locator("section[aria-labelledby=facts-title]").getByText(text, { exact: true })).toBeVisible();
    }
    const repo = "https://github.com/jairajsaraf/realtime-agentic-data-platform";
    await expect(page.locator(`a[href="${repo}#readme"]`)).toBeVisible();
    await expect(page.locator(`a[href="${repo}/tree/main/docs/adr"]`)).toBeVisible();
    expect(api).toEqual([]);
});
test("skip link target is programmatically focusable", async ({ page }) => {
    await page.goto("/how-its-built");
    await expect(page.locator("main#content")).toHaveAttribute("tabindex", "-1");
    await page.getByRole("link", { name: "Skip to content" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("main#content")).toBeFocused();
});
