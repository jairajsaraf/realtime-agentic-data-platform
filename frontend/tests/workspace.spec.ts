import { test, expect } from "@playwright/test";
const observation = { icao24: "f00003", callsign: "DEMO03", latitude: 50.8, longitude: 3.6, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic_demo" };
test.beforeEach(async ({ page }) => { await page.route("https://tile.openstreetmap.org/**", route => route.abort()); await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } })); await page.route("**/api/map", route => route.fulfill({ json: { snapshot_id: "6939771386946905263", mode: "synthetic", window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, partial: false, observations: [observation] } })); });
test("real request result remains escaped, exact evidence is inspectable, Datadog is optional", async ({ page }) => { const thirdParty: string[] = []; page.on("request", r => { if (r.url().includes("datadoghq"))
    thirdParty.push(r.url()); }); await page.route("**/api/ask", route => route.fulfill({ json: { answer: '<script>window.compromised=true</script>', complete: true, error: null, turns: 1, tokens: null, provenance: [{ endpoint: "GET /flights", snapshot_id: "6939771386946905263" }], tool_events: [{ event: "tool_result", data: { snapshot_id: "6939771386946905263" } }] } })); await page.goto("/"); await page.getByRole("button", { name: "Ask agent" }).click(); await expect(page.getByText('<script>window.compromised=true</script>', { exact: true })).toBeVisible(); await page.getByText("Inspect executed tools and evidence").click(); await expect(page.getByText('"snapshot_id": "6939771386946905263"', { exact: false })).toBeVisible(); expect(await page.evaluate(() => document.querySelectorAll('.answer script').length)).toBe(0); await page.getByRole("switch").click(); await expect(page.getByText("The live dashboard is not configured.", { exact: false })).toBeVisible(); await page.getByRole("switch").click(); await expect(page.locator("iframe")).toHaveCount(0); expect(thirdParty).toEqual([]); });
test("mobile has dedicated exploration and restores focus", async ({ page }) => { await page.setViewportSize({ width: 390, height: 844 }); await page.goto("/"); await page.getByRole("button", { name: "Explore map" }).click(); await expect(page.getByRole("heading", { name: "Explore observations" })).toBeVisible(); await expect(page.getByLabel("Select aircraft")).toBeVisible(); expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true); await page.keyboard.press("Escape"); await expect(page.getByRole("button", { name: "Explore map" })).toBeFocused(); await expect(page.getByLabel("What would you like to know?")).toBeVisible(); });
test("provider errors remain actionable", async ({ page }) => { await page.route("**/api/ask", route => route.fulfill({ status: 429, json: { detail: { message: "The agent is busy. Try again shortly." } } })); await page.goto("/"); await page.getByRole("button", { name: "Ask agent" }).click(); await expect(page.locator('.error[role="alert"]')).toContainText("busy"); });
test("unavailable readiness never enables model calls", async ({ page }) => { await page.route("**/api/status", route => route.fulfill({ status: 503, json: { detail: { message: "unavailable" } } })); await page.goto("/"); await expect(page.getByRole("button", { name: "Ask agent" })).toBeDisabled(); await expect(page.locator("#connection")).toContainText("starting or unavailable"); });
test("proxy rejects cross-origin, invalid and unconfigured requests without exposing configuration", async ({ request }) => { const badOrigin = await request.post("/api/ask", { headers: { Origin: "https://untrusted.example" }, data: { question: "hello" } }); expect(badOrigin.status()).toBe(403); const badInput = await request.post("/api/ask", { data: { question: " " } }); expect(badInput.status()).toBe(400); const unavailable = await request.get("/api/status"); expect(unavailable.status()).toBe(503); expect(JSON.stringify(await unavailable.json())).not.toMatch(/token|127\.0\.0\.1|RTDP_/i); });

test("headings rotate aircraft and missing heading stays neutral", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator('[data-heading="60"] path')).toHaveAttribute("transform", "rotate(60 16 16)");
    await page.screenshot({ path: "test-results/workspace-desktop.png", fullPage: true });
    await page.route("**/api/map", route => route.fulfill({ json: {
        snapshot_id: "6939771386946905263", mode: "synthetic",
        window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" },
        partial: true, observations: [{ ...observation, true_track: null }],
    } }));
    await page.reload();
    await expect(page.locator('[data-heading="unknown"] circle')).toBeAttached();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: "test-results/workspace-mobile.png", fullPage: true });
});

test("hidden documents pause map polling and resume without model calls", async ({ page }) => {
    let reads = 0;
    let asks = 0;
    await page.route("**/api/map", route => {
        reads++;
        return route.fulfill({ json: {
            snapshot_id: "6939771386946905263", mode: "synthetic", partial: false,
            window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" },
            observations: [observation],
        } });
    });
    await page.route("**/api/ask", route => { asks++; return route.abort(); });
    await page.clock.install();
    await page.goto("/");
    await expect.poll(() => reads).toBe(1);
    await page.evaluate(() => {
        Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
        document.dispatchEvent(new Event("visibilitychange"));
    });
    await page.clock.fastForward(120000);
    expect(reads).toBe(1);
    await page.evaluate(() => {
        Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
        document.dispatchEvent(new Event("visibilitychange"));
    });
    await expect.poll(() => reads).toBe(2);
    await page.getByRole("button", { name: "Explore map" }).click();
    await expect(page.getByLabel("Select aircraft")).toBeVisible();
    expect(asks).toBe(0);
});
