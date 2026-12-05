import { test, expect, type Page } from "@playwright/test";
const observation = { icao24: "f00003", callsign: "DEMO03", latitude: 50.8, longitude: 3.6, true_track: 60, time_position: 1793276100, last_contact: 1793276100, event_time: "2026-10-29T12:15:00Z", ingest_time: "2026-10-29T12:15:00Z", source_name: "opensky_synthetic_demo" };
const proposal = { id: "p-1", action: "refresh_map", description: "Refresh the map from the live source." };
const sse = (kind: string, data: unknown) => `event: ${kind}\ndata: ${JSON.stringify(data)}\n\n`;
const done = { answer: "Done.", complete: true, error: null, turns: 1, tokens: null, provenance: [{ endpoint: "GET /flights", snapshot_id: "6939771386946905263" }], tool_events: [] as unknown[] };
const stream = (page: Page, body: string) => page.route("**/api/ask", route => route.fulfill({ status: 200, contentType: "text/event-stream", body }));
const ask = (page: Page) => page.getByRole("button", { name: "Ask agent" }).click();
test.beforeEach(async ({ page }) => {
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await page.route("**/api/status", route => route.fulfill({ json: { status: "ready", mode: "synthetic", model_configured: true, busy: false } }));
  await page.route("**/api/map", route => route.fulfill({ json: { snapshot_id: "6939771386946905263", mode: "synthetic", window: { start: "2026-10-29T12:00:00Z", end: "2026-10-29T12:15:00Z" }, partial: false, observations: [observation] } }));
});

test.describe("layout", () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test("one scroller in the agent region at 1440x900", async ({ page }) => {
    const events = Array.from({ length: 30 }, (_, i) => ({ event: "tool_result", data: { tool_name: "get_flights", n: i, note: "x".repeat(200) } }));
    await stream(page, sse("done", { ...done, answer: "Long answer.\n".repeat(20), tool_events: events }));
    await page.goto("/");
    await ask(page);
    await page.getByText("Inspect executed tools and evidence").click();
    await expect(page.getByText("Long answer.").first()).toBeVisible();
    const n = await page.evaluate(() => [...document.querySelectorAll("#agent, #agent *")].filter(e => { const o = getComputedStyle(e).overflowY; return (o === "auto" || o === "scroll") && e.scrollHeight > e.clientHeight; }).length);
    expect(n).toBeLessThanOrEqual(1);
  });
  test("composer stays visible after a long answer", async ({ page }) => {
    await stream(page, sse("done", { ...done, answer: "Long answer.\n".repeat(60) }));
    await page.goto("/");
    await ask(page);
    await expect(page.getByText("Long answer.").first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Ask agent" })).toBeInViewport();
  });
  test("a very tall textarea cannot push Ask agent out of the dock", async ({ page }) => {
    await page.goto("/");
    await page.locator("#question").evaluate(e => { e.style.height = "900px"; });
    await expect(page.getByRole("button", { name: "Ask agent" })).toBeInViewport();
  });
  test("proposal slot is pinned", async ({ page }) => {
    await stream(page, sse("done", { ...done, answer: "Long answer.\n".repeat(60), complete: false, proposal }));
    await page.goto("/");
    await ask(page);
    await expect(page.getByRole("heading", { name: "Proposed Action" })).toBeInViewport();
    await expect(page.getByRole("button", { name: "Approve" })).toBeInViewport();
  });
});

test.describe("timeline", () => {
  test("no streamed text survives done", async ({ page }) => {
    await stream(page, sse("text", { turn: 1, text: "UNIQUE-DRAFT-7" }) + sse("done", done));
    await page.goto("/");
    await ask(page);
    await expect(page.getByText("Done.", { exact: true })).toBeVisible();
    await expect(page.locator(".draft-copy")).toHaveCount(0);
    await expect(page.getByText("UNIQUE-DRAFT-7")).toHaveCount(0);
    expect(await page.evaluate(() => document.body.innerText.includes("UNIQUE-DRAFT-7"))).toBe(false);
  });
  test("timeline rebuilt from tool_events", async ({ page }) => {
    const call = (id: string) => ({ event: "tool_call", data: { name: "get_flights", args: {}, id } });
    await stream(page, sse("done", { ...done, tool_events: [call("a"), { event: "tool_result", data: { tool_name: "get_flights" } }, call("b"), { event: "tool_result", data: { snapshot_id: "x" } }] }));
    await page.goto("/");
    await ask(page);
    const rows = page.locator(".timeline li");
    await expect(rows).toHaveCount(1);
    await expect(rows).toContainText("get_flights");
    await expect(rows).toContainText("2");
  });
  test("rows keep first-seen order and results-only tools are counted", async ({ page }) => {
    const r = (n: string) => ({ event: "tool_result", data: { tool_name: n } });
    await stream(page, sse("done", { ...done, tool_events: [r("search_docs"), { event: "tool_call", data: { name: "get_flights", args: {}, id: "a" } }, r("search_docs"), r("get_flights")] }));
    await page.goto("/");
    await ask(page);
    const rows = page.locator(".timeline li");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText("search_docs");
    await expect(rows.nth(0)).toContainText("2 lookups");
    await expect(rows.nth(1)).toContainText("get_flights");
    await expect(rows.nth(1)).toContainText("1 lookup");
  });
  test("a dropped stream leaves no live rows or draft", async ({ page }) => {
    await stream(page, sse("tool_call", { name: "get_flights", args: {}, id: "a" }) + sse("text", { turn: 1, text: "UNIQUE-DRAFT-10" }));
    await page.goto("/");
    await ask(page);
    await expect(page.locator('.error[role="alert"]')).toContainText("connection closed");
    await expect(page.locator(".timeline li")).toHaveCount(0);
    await expect(page.getByText("UNIQUE-DRAFT-10")).toHaveCount(0);
  });
  test("error clears the timeline", async ({ page }) => {
    await stream(page, sse("tool_call", { name: "get_flights", args: {}, id: "a" }) + sse("text", { turn: 1, text: "UNIQUE-DRAFT-8" }) + sse("error", { detail: { message: "Provider failed." } }));
    await page.goto("/");
    await ask(page);
    await expect(page.locator('.error[role="alert"]')).toContainText("Provider failed.");
    await expect(page.locator(".timeline li")).toHaveCount(0);
    await expect(page.getByText("UNIQUE-DRAFT-8")).toHaveCount(0);
  });
});

test("running state shows one row per tool and the draft, then clears on done", async ({ page }) => {
  await page.addInitScript(() => {
    const real = window.fetch.bind(window); let ctl: ReadableStreamDefaultController<Uint8Array>;
    (window as any).push = (t: string) => ctl.enqueue(new TextEncoder().encode(t));
    window.fetch = (input: any, init?: any) => String(input?.url ?? input).includes("/api/ask") ? Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(c) { ctl = c; } }), { headers: { "content-type": "text/event-stream" } })) : real(input, init);
  });
  await page.goto("/");
  await ask(page);
  const frame = (k: string, d: unknown) => `event: ${k}
data: ${JSON.stringify(d)}

`;
  await page.evaluate(t => (window as any).push(t), frame("tool_call", { name: "get_flights", args: {}, id: "a" }) + frame("tool_call", { name: "get_flights", args: {}, id: "b" }) + frame("text", { turn: 2, text: "UNIQUE-DRAFT-9" }));
  await expect(page.locator(".timeline li").filter({ hasText: "get_flights" })).toHaveCount(1);
  await expect(page.locator(".timeline li").filter({ hasText: "get_flights" })).toContainText("2");
  await expect(page.getByText("Draft only, not yet the answer.")).toBeVisible();
  await expect(page.getByText("UNIQUE-DRAFT-9")).toBeVisible();
  await page.evaluate(t => (window as any).push(t), frame("done", { answer: "Done.", complete: true, error: null, turns: 1, tokens: null, provenance: [], tool_events: [] }));
  await expect(page.getByText("Done.", { exact: true })).toBeVisible();
  await expect(page.getByText("UNIQUE-DRAFT-9")).toHaveCount(0);
  await expect(page.locator(".timeline li")).toHaveCount(0);
});

test.describe("approval states", () => {
  const withDecision = async (page: Page, answer: string) => {
    await stream(page, sse("proposal", proposal) + sse("done", { ...done, complete: false, answer: "Waiting for approval.", proposal }));
    await page.route("**/api/ask/decision", route => route.fulfill({ json: { ...done, answer, proposal: null } }));
    await page.goto("/");
    await ask(page);
    await expect(page.getByRole("heading", { name: "Proposed Action" })).toBeVisible(); // pending
  };
  test("approved", async ({ page }) => {
    await withDecision(page, "Map refreshed.");
    await page.getByRole("button", { name: "Approve" }).click();
    await expect(page.getByText("You approved this action.", { exact: true })).toBeVisible();
    await expect(page.locator("#question")).toBeFocused();
    await expect(page.locator("#connection")).toHaveText("Answer ready.");
    await expect(page.getByRole("heading", { name: "Proposed Action" })).toHaveCount(0);
  });
  test("rejected", async ({ page }) => {
    await withDecision(page, "Nothing was changed.");
    await page.getByRole("button", { name: "Reject" }).click();
    await expect(page.getByText("You rejected this action. Nothing ran.")).toBeVisible();
    await expect(page.locator("#question")).toBeFocused();
    await expect(page.getByRole("heading", { name: "Proposed Action" })).toHaveCount(0);
  });
});

test.describe("focus", () => {
  test("stays on the question while running, and lands there when the run ends", async ({ page }) => {
    let release!: () => void; const gate = new Promise<void>(r => { release = r; });
    await page.route("**/api/ask", async route => { await gate; await route.fulfill({ status: 200, headers: { "x-demo-session": "s1" }, contentType: "text/event-stream", body: sse("done", done) }); });
    await page.goto("/");
    await ask(page);
    await expect(page.getByRole("button", { name: "Agent running…" })).toBeDisabled();
    await expect(page.locator("#question")).toBeFocused();
    release();
    await expect(page.getByText("Done.", { exact: true })).toBeVisible();
    await expect(page.locator("#question")).toBeFocused();
    await expect(page.locator("#connection")).toHaveText("Answer ready.");
    await page.getByRole("button", { name: "New conversation" }).focus();
    await page.getByRole("button", { name: "New conversation" }).click();
    await expect(page.getByRole("button", { name: "New conversation" })).toHaveCount(0);
    await expect(page.locator("#question")).toBeFocused();
  });
  test("lands on the question after an error", async ({ page }) => {
    await stream(page, sse("error", { detail: { message: "Provider failed." } }));
    await page.goto("/");
    await ask(page);
    await expect(page.locator('.error[role="alert"]')).toBeVisible();
    await expect(page.locator("#question")).toBeFocused();
  });
});
