import { test, expect, type Page } from "@playwright/test";

const old = { icao24: "f00003", callsign: "DEMO03", latitude: 50.8, longitude: 3.6, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:03Z", source_name: "opensky_synthetic" };
const full = { ...old, origin_country: "Belgium", baro_altitude: 10000, geo_altitude: 10100, on_ground: false, velocity: 250, vertical_rate: 0, squawk: "1000", spi: false, position_source: 0, category: 4 };
const frame = (observations: unknown[]) => ({ snapshot_id: "6939771386946905263", mode: "synthetic", partial: false, window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, observations });

async function mocks(page: Page, observations: unknown[]) {
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("https://tiles.stadiamaps.com/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: frame(observations) }));
}
const open = async (page: Page, id = "f00003") => {
  await page.goto("/");
  // Groups start collapsed (a lone group starts open): expand every closed one so any aircraft row renders.
  const row = page.locator(`#aircraft-list [data-icao24="${id}"]`);
  await expect(page.locator("#aircraft-list .group-head").first()).toBeVisible();
  const closed = page.locator("#aircraft-list .group-head[aria-expanded=false]");
  while (await closed.count()) await closed.first().click();
  await row.click(); await expect(page.locator(".card")).toBeVisible();
};

test("full fields", async ({ page }) => {
  await mocks(page, [full]);
  await open(page);
  const card = page.locator(".card");
  for (const t of ["32,808 ft", "486 kt", "Level", "1000", "ADS-B", "Airline (inferred from callsign prefix)", "Belgium"]) await expect(card).toContainText(t);
  await expect(card.locator("dd", { hasText: /^Large/ })).toHaveCount(1);
  await expect(card).not.toContainText("Special purpose indicator");
  await expect(card.locator(".card-foot")).toContainText("Source Synthetic data.");
});

test("old backend without the new fields", async ({ page }) => {
  await mocks(page, [old]);
  await open(page);
  const card = page.locator(".card");
  for (const label of ["Origin country (inferred)", "Altitude", "Airborne or on ground", "Ground speed", "Vertical rate", "Squawk", "Position source", "Emitter category"])
    await expect(card.locator("div", { has: page.getByText(label, { exact: true }) }).last()).toContainText("Not reported");
  await expect(card).not.toContainText("Special purpose indicator");
  const body = await card.innerText();
  expect(body).not.toMatch(/undefined|NaN/);
});

test("airline row follows the callsign prefix", async ({ page }) => {
  await mocks(page, [{ ...old, callsign: "UAL123" }, { ...old, icao24: "f00004", callsign: "DEMO04" }]);
  await open(page);
  await expect(page.locator(".card dd", { hasText: /· UAL$|ICAO Prefix UAL/ })).toHaveCount(1);
  await page.locator('#aircraft-list [data-icao24="f00004"]').click();
  await expect(page.locator(".card")).toContainText("Not inferred: the callsign does not follow the airline pattern");
});

test("the special purpose indicator appears only when set", async ({ page }) => {
  await mocks(page, [{ ...full, spi: true }]);
  await open(page);
  await expect(page.locator(".card")).toContainText("Special purpose indicator");
});

for (const exploring of [false, true]) {
  test(`card and strip never overlap at 1100x900 (exploring: ${exploring})`, async ({ page }) => {
    await page.setViewportSize({ width: 1100, height: 900 });
    await mocks(page, [full]);
    // A long data version wraps the strip onto more lines; the card must follow it.
    await page.route("**/api/map", route => route.fulfill({ json: { ...frame([full]), snapshot_id: "6939771386946905263".repeat(4) } }));
    await open(page);
    if (exploring) await page.getByRole("button", { name: "Explore map" }).click();
    await expect(page.locator(".card")).toBeVisible();
    const hits = async () => {
      const card = (await page.locator(".card").boundingBox())!;
      const others = [".chart-strip", ".map-legend", ".notice", ".map-heading", ".leaflet-control-zoom"];
      for (const sel of others) {
        const loc = page.locator(sel);
        if (!(await loc.count())) continue;
        if (!(await loc.first().isVisible())) continue;
        const b = (await loc.first().boundingBox())!;
        if (card.x < b.x + b.width && b.x < card.x + card.width && card.y < b.y + b.height && b.y < card.y + card.height) return sel;
      }
      return "none";
    };
    await expect.poll(hits).toBe("none");
    const card = (await page.locator(".card").boundingBox())!;
    const foot = (await page.locator(".card-foot").boundingBox())!;
    expect(foot.y).toBeGreaterThanOrEqual(card.y);
    expect(foot.y + foot.height).toBeLessThanOrEqual(card.y + card.height + 0.5);
  });
}

test("a sub-metre altitude never shows negative zero in the tooltip", async ({ page }) => {
  await mocks(page, [{ ...full, baro_altitude: -0.4, geo_altitude: 0.4 }]);
  await open(page);
  const spans = page.locator(".card dd .line span[title]");
  await expect(spans).toHaveCount(2);
  for (const t of await spans.evaluateAll(els => els.map(e => e.getAttribute("title")))) expect(t).toBe("0 m");
});

test("ingest delay is shown in human units with exact seconds in the tooltip", async ({ page }) => {
  await mocks(page, [{ ...full, ingest_time: "2026-10-29T13:19:05Z" }]);
  await open(page);
  const delay = page.locator(".card dt", { hasText: "Ingest delay" }).locator("xpath=following-sibling::dd[1]").locator("span[title]");
  await expect(delay).toHaveText("1 h 4 min");
  await expect(delay).toHaveAttribute("title", "3,845 s");
});
