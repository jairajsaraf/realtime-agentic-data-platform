import { test, expect, type Page } from "@playwright/test";

const row = { icao24: "f00003", callsign: "DEMO03", latitude: 50.8, longitude: 3.6, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic" };
const frame = (observations: unknown[], mode = "synthetic") => ({ snapshot_id: "6939771386946905263", mode, partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations });
const ready = { status: "ready", mode: "synthetic", model_configured: true, busy: false };

async function mocks(page: Page, map: unknown = frame([row]), status: unknown = ready, { tiles = true } = {}) {
  if (tiles) {
    await page.route("https://tile.openstreetmap.org/**", r => r.abort());
    await page.route("https://tiles.stadiamaps.com/**", r => r.abort());
  }
  await page.route("**/api/status", r => r.fulfill({ json: status }));
  await page.route("**/api/map", r => r.fulfill({ json: map }));
}
const openRow = async (page: Page) => {
  const closed = page.locator("#aircraft-list .group-head[aria-expanded=false]");
  await expect(page.locator("#aircraft-list .group-head").first()).toBeVisible();
  while (await closed.count()) await closed.first().click();
  await page.locator('#aircraft-list [data-icao24="f00003"]').click();
  await expect(page.locator(".card")).toBeVisible();
};

test("loading: map, sidebar and composer say what they wait for", async ({ page }) => {
  const slow = (r: { fulfill: (o: { json: unknown }) => Promise<void> }, json: unknown) => new Promise<void>(res => setTimeout(() => res(r.fulfill({ json })), 2000));
  await page.route("https://tile.openstreetmap.org/**", r => r.abort());
  await page.route("https://tiles.stadiamaps.com/**", r => r.abort());
  await page.route("**/api/status", r => slow(r, ready));
  await page.route("**/api/map", r => slow(r, frame([row])));
  await page.goto("/");
  await expect(page.getByText("Waiting for observation data…").first()).toBeVisible();
  await expect(page.getByText("Connecting to the demo backend…")).toBeVisible();
  await expect(page.getByText("Waiting for observation data…")).toHaveCount(0);
});

test("stale: an old OpenSky position dims the marker and the card says Stale", async ({ page }) => {
  await mocks(page, frame([row], "opensky"));
  await page.clock.setFixedTime((row.time_position + 120) * 1000);
  await page.goto("/");
  await expect(page.locator(".aircraft-marker[title=DEMO03]")).toHaveCSS("opacity", "0.4");
  await openRow(page);
  await expect(page.locator(".card")).toContainText("Stale");
});

test("empty: no observations explains itself and keeps the starter chips", async ({ page }) => {
  await mocks(page, frame([]));
  await page.goto("/");
  await expect(page.locator("#aircraft-list").getByText("No valid positions in this window.")).toBeVisible();
  for (const chip of ["Count aircraft", "Inspect DEMO03", "Diagnose quality"]) await expect(page.getByRole("button", { name: chip })).toBeVisible();
});

test("model not configured: the composer says so and Ask stays disabled", async ({ page }) => {
  await mocks(page, frame([row]), { ...ready, model_configured: false });
  await page.goto("/");
  await expect(page.locator("#connection")).toContainText("The agent is not set up on this demo; the map still works.");
  await expect(page.getByRole("button", { name: "Ask agent" })).toBeDisabled();
});

test("tiles unavailable: a notice explains and the aircraft stay usable", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await expect(page.getByText("Map tiles are unavailable. The chart grid, aircraft and agent remain usable.")).toBeVisible();
  await expect(page.locator(".aircraft-marker[title=DEMO03]")).toBeVisible();
});

test("reduced motion: the marker glyph does not fade in", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mocks(page);
  await page.goto("/");
  // The fade-in lives on a child glyph and lasts 300 ms, so read it in the frame the marker appears.
  const seen = await page.waitForFunction(() => { const m = document.querySelector(".aircraft-marker"); return m ? { n: m.getAnimations({ subtree: true }).length } : null; });
  expect((await seen.jsonValue())!.n).toBe(0);
});

test("reduced motion: the group chevron does not transition", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mocks(page);
  await page.goto("/");
  const head = page.locator('#aircraft-list .group-head:not([aria-disabled="true"])').first();
  await expect(head).toBeVisible();
  const before = await head.getAttribute("aria-expanded");
  // The transition lasts 150 ms, so click and read two frames later.
  const running = await head.evaluate(async el => { (el as HTMLElement).click(); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return el.querySelector(".chev")!.getAnimations().length; });
  expect(await head.getAttribute("aria-expanded")).not.toBe(before);
  expect(running).toBe(0);
});

test("error boundary: the skip link focuses the main region when the list is missing", async ({ page }) => {
  // A callsign that is not a string passes response validation but throws while rendering.
  await mocks(page, frame([{ ...row, callsign: 123 }]));
  await page.goto("/");
  const main = page.locator("main#content");
  await expect(page.getByRole("heading", { name: "The workspace could not display this response." })).toBeVisible();
  await page.locator(".skip-link").focus();
  await page.keyboard.press("Enter");
  await expect(main).toBeFocused();
});

test("before the first frame the source pill makes no claim; a synthetic frame then says so", async ({ page }) => {
  await page.route("https://tile.openstreetmap.org/**", r => r.abort());
  await page.route("https://tiles.stadiamaps.com/**", r => r.abort());
  await page.route("**/api/status", r => r.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  let release!: () => void;
  const held = new Promise<void>(r => { release = r; });
  await page.route("**/api/map", async r => { await held; await r.fulfill({ json: { snapshot_id: "1", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations: [{ icao24: "a00001", callsign: "UAL1", latitude: 50, longitude: 3, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic" }] } }); });
  await page.goto("/");
  await expect(page.locator(".chart-strip")).toBeVisible();
  await expect(page.locator(".mode-pill")).toHaveCount(0);
  await expect(page.locator(".map-legend")).not.toContainText("Synthetic");
  release();
  await expect(page.locator(".mode-pill")).toHaveText("Synthetic data");
  await expect(page.locator(".map-legend")).toContainText("Synthetic position");
});
