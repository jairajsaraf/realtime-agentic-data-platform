import { test, expect, type Page } from "@playwright/test";

const row = (icao24: string, callsign: string, latitude: number, longitude: number) => ({ icao24, callsign, latitude, longitude, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic" });
const frame = (observations: unknown[]) => ({ snapshot_id: "6939771386946905263", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations });
const mixed = [row("a00001", "UAL1", 50.1, 3.1), row("a00002", "UAL2", 50.2, 3.3), row("a00003", "AAL1", 50.3, 3.5), row("a00004", "N123AB", 50.4, 3.7), row("a00005", "", 50.5, 3.9), row("a00006", "BAW1", 50.6, 4.1)];
const padded = [...mixed, row("a00007", " ual9 ", 50.7, 4.3)];
const demo = [row("f00003", "DEMO03", 50.8, 3.6), row("f00004", "DEMO04", 50.9, 3.9)];

async function mocks(page: Page, observations: unknown[] = mixed) {
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(observations) }));
}
const headers = (page: Page) => page.locator("#aircraft-list .group-head");

test("groups are ordered and the largest opens by default", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await expect(headers(page)).toHaveCount(5);
  const texts = await headers(page).allInnerTexts();
  expect(texts.map(t => t.replace(/\s+/g, " "))).toEqual([
    expect.stringContaining("United Airlines · UAL"), expect.stringContaining("American Airlines · AAL"), expect.stringContaining("British Airways · BAW"),
    expect.stringContaining("Other Callsigns"), expect.stringContaining("No Callsign"),
  ]);
  await expect(headers(page).first()).toHaveAttribute("aria-expanded", "true"); // UAL has the most aircraft
  for (const h of (await headers(page).all()).slice(1)) await expect(h).toHaveAttribute("aria-expanded", "false");
  const summary = page.locator(".platform-line");
  await expect(summary).toBeVisible();
  await expect(summary.getByRole("link", { name: "How It's Built" })).toHaveAttribute("href", "/how-its-built");
  await expect(page.getByText("Select an aircraft to inspect it on the map.")).toBeVisible();
  await expect(page.getByText("Grouped by the first three letters of the callsign.")).toBeVisible();
});

test("clicking a header expands its group", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await headers(page).nth(1).click();
  await expect(headers(page).nth(1)).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator('#aircraft-list [data-icao24="a00003"]')).toBeVisible();
  await expect(page.locator('#aircraft-list [data-icao24="a00001"]')).toBeVisible();
  await expect(page.locator('#aircraft-list [data-icao24="a00006"]')).toHaveCount(0);
});

test("selecting from the map expands the group and presses the row", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await expect(headers(page).nth(1)).toHaveAttribute("aria-expanded", "false"); // AAL starts closed
  await page.locator('.aircraft-marker[title="AAL1"]').click();
  await expect(headers(page).nth(1)).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator('#aircraft-list [data-icao24="a00003"]')).toHaveAttribute("aria-pressed", "true");
});

test("closing the card after collapsing the group does not drop focus to the page", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.locator('.aircraft-marker[title="UAL2"]').click();
  await headers(page).first().click();
  await expect(headers(page).first()).toHaveAttribute("aria-expanded", "false");
  await page.getByRole("button", { name: "Close" }).click();
  await expect(page.locator("body")).not.toBeFocused();
});

test("credit names Wikidata (CC0) and links to P230", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  const credit = page.locator("#aircraft-list .credit");
  await expect(credit).toContainText("Airline names from Wikidata (CC0), retrieved");
  await expect(credit.locator("a")).toHaveAttribute("href", "https://www.wikidata.org/wiki/Property:P230");
});

test("a single group starts expanded", async ({ page }) => {
  await mocks(page, demo);
  await page.goto("/");
  await expect(headers(page)).toHaveCount(1);
  await expect(headers(page)).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator('#aircraft-list [data-icao24="f00003"]')).toBeVisible();
});

test("filter matches callsign case-insensitively and opens the group", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  const find = page.getByLabel("Find callsign or ICAO24");
  await find.fill("ual");
  await expect(headers(page)).toHaveCount(1);
  await expect(headers(page)).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator("#aircraft-list [data-icao24]")).toHaveCount(2);
  await expect(page.locator("#aircraft-list .count")).toHaveText("2 of 6");
  await expect(headers(page)).toHaveAttribute("aria-disabled", "true");
  await find.fill("");
  await expect(page.locator("#aircraft-list .count")).toHaveText("6");
  await expect(headers(page).first()).not.toHaveAttribute("aria-disabled", "true");
});

test("a padded lowercase callsign matches an uppercase query", async ({ page }) => {
  await mocks(page, padded);
  await page.goto("/");
  await page.getByLabel("Find callsign or ICAO24").fill("UAL9");
  await expect(page.locator('#aircraft-list [data-icao24="a00007"]')).toBeVisible();
});

test("a poll that adds a group keeps the lone open group open", async ({ page }) => {
  let reads = 0;
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(reads++ === 0 ? demo : [...demo, row("a00001", "UAL1", 50.1, 3.1)]) }));
  await page.clock.install();
  await page.goto("/");
  await expect(headers(page)).toHaveCount(1);
  await expect(headers(page)).toHaveAttribute("aria-expanded", "true");
  await page.clock.fastForward(31000);
  await expect(headers(page)).toHaveCount(2);
  await expect(headers(page).filter({ hasText: "United Airlines" })).toHaveAttribute("aria-expanded", "false");
  await expect(headers(page).filter({ hasNotText: "United Airlines" })).toHaveAttribute("aria-expanded", "true");
});

test("filter matches an ICAO24 fragment", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await page.getByLabel("Find callsign or ICAO24").fill("0006");
  await expect(page.locator("#aircraft-list [data-icao24]")).toHaveCount(1);
  await expect(page.locator('#aircraft-list [data-icao24="a00006"]')).toBeVisible();
});

test("no match shows a message, and clearing restores the groups", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await headers(page).nth(1).click();
  const find = page.getByLabel("Find callsign or ICAO24");
  await find.fill("zzz");
  await expect(page.getByText('No aircraft match "zzz".')).toBeVisible();
  await find.fill("");
  await expect(headers(page)).toHaveCount(5);
  await expect(headers(page).nth(0)).toHaveAttribute("aria-expanded", "true");
  await expect(headers(page).nth(1)).toHaveAttribute("aria-expanded", "true");
  await expect(headers(page).nth(2)).toHaveAttribute("aria-expanded", "false");
});

test("header clicks during a filter do not change the restored state", async ({ page }) => {
  await mocks(page);
  await page.goto("/");
  await headers(page).nth(1).click();
  const find = page.getByLabel("Find callsign or ICAO24");
  await find.fill("aal");
  await headers(page).first().click({ force: true }); // aria-disabled headers fail Playwright actionability
  await find.fill("");
  await expect(headers(page).nth(1)).toHaveAttribute("aria-expanded", "true");
});

for (const width of [390, 375]) test(`no horizontal overflow at ${width} px with a group open`, async ({ page }) => {
  await mocks(page);
  await page.setViewportSize({ width, height: 844 });
  await page.goto("/");
  await expect(headers(page).first()).toHaveAttribute("aria-expanded", "true");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("expanding the largest group never grows the document", async ({ page }) => {
  const plan: [string, number][] = [["UAL", 30], ["AAL", 25], ["DAL", 20], ["SWA", 15], ["BAW", 6], ["N", 12], ["", 4], ["ZZZ", 10]];
  let i = 1;
  const many = plan.flatMap(([p, n]) => Array.from({ length: n }, (_, k) => row(`a${String(i++).padStart(5, "0")}`, p === "" ? "" : p === "N" ? `N${100 + k}AB` : `${p}${100 + k}`, 28 + (i % 90) / 10, -100 + (i % 80) / 10)));
  expect(many).toHaveLength(122);
  await mocks(page, many);
  for (const size of [{ width: 1440, height: 900 }, { width: 1280, height: 720 }]) {
    await page.setViewportSize(size);
    await page.goto("/");
    await expect(headers(page).first()).toHaveAttribute("aria-expanded", "true"); // opens by default
    await expect(page.locator("#aircraft-list [data-icao24]")).toHaveCount(30);
    expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBeLessThanOrEqual(size.height);
  }
});
