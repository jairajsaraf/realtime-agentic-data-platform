import { test, expect } from "@playwright/test";
import { proxy, proxyStream } from "../lib/proxy";
import { POST } from "../app/api/ask/route";
import { POST as DECIDE } from "../app/api/ask/decision/route";

test.describe.configure({ mode: "serial" });

type Call = { url: string; session: string | null; body?: string };
const realFetch = globalThis.fetch, env = { url: process.env.RTDP_DEMO_BACKEND_URL, token: process.env.RTDP_DEMO_SERVICE_TOKEN };
let calls: Call[] = [];
const stub = (...replies: Response[]) => { calls = []; globalThis.fetch = (async (url: URL, init: RequestInit) => { calls.push({ url: new URL(url).pathname, session: new Headers(init.headers).get("x-demo-session"), ...(init.body && String(url).endsWith("/decision") ? { body: String(init.body) } : {}) }); return replies.shift()!; }) as typeof fetch; };
const sse = (id?: string) => new Response("event: done\ndata: {}\n\n", { headers: { "content-type": "text/event-stream", ...(id ? { "x-demo-session": id } : {}) } });
const ok = (id?: string) => Response.json({ answer: "a" }, { headers: id ? { "x-demo-session": id } : {} });
test.beforeEach(() => { process.env.RTDP_DEMO_BACKEND_URL = "http://127.0.0.1:9/"; process.env.RTDP_DEMO_SERVICE_TOKEN = "test-only"; });
test.afterEach(() => { globalThis.fetch = realFetch; for (const [k, v] of [["RTDP_DEMO_BACKEND_URL", env.url], ["RTDP_DEMO_SERVICE_TOKEN", env.token]] as const) { if (v === undefined) delete process.env[k]; else process.env[k] = v; } });

test("stream forwards the session upstream and returns the upstream id", async () => {
    stub(sse("srv-1"));
    const response = await proxyStream({ question: "hi" }, "new");
    expect(calls).toEqual([{ url: "/demo/ask/stream", session: "new" }]);
    expect(response.headers.get("x-demo-session")).toBe("srv-1");
});

test("a 404 stream falls back to /demo/ask with the same header", async () => {
    stub(new Response("nope", { status: 404 }), ok("srv-2"));
    const response = await proxyStream({ question: "hi" }, "srv-0");
    expect(calls).toEqual([{ url: "/demo/ask/stream", session: "srv-0" }, { url: "/demo/ask", session: "srv-0" }]);
    expect(response.headers.get("x-demo-session")).toBe("srv-2");
});

test("no session sends no header and returns none", async () => {
    stub(ok());
    const response = await proxy("ask", { question: "hi" });
    expect(calls).toEqual([{ url: "/demo/ask", session: null }]);
    expect(response.headers.get("x-demo-session")).toBeNull();
});

test("an upstream id that fails the format check is dropped", async () => {
    stub(sse("bad id!"), ok("x".repeat(129)));
    expect((await proxyStream({ question: "hi" }, "new")).headers.get("x-demo-session")).toBeNull();
    expect((await proxy("ask", { question: "hi" }, "new")).headers.get("x-demo-session")).toBeNull();
});

test("conversation_full maps to 409 and keeps a valid session header", async () => {
    stub(Response.json({ detail: { code: "conversation_full", message: "internal" } }, { status: 409, headers: { "x-demo-session": "srv-3" } }));
    const response = await proxyStream({ question: "hi" }, "srv-3");
    expect(response.status).toBe(409);
    expect((await response.json()).detail.message).toBe("This conversation reached its question limit. Start a new conversation.");
    expect(response.headers.get("x-demo-session")).toBe("srv-3");
});

test("the route forwards a valid session header and drops an invalid one", async () => {
    const send = (session: string) => POST(new Request("http://localhost:3000/api/ask", { method: "POST", headers: { origin: "http://localhost:3000", "content-type": "application/json", "x-demo-session": session }, body: JSON.stringify({ question: "hi" }) }));
    stub(ok("srv-4"));
    const good = await send("srv-4");
    expect(calls[0].session).toBe("srv-4");
    expect(good.headers.get("x-demo-session")).toBe("srv-4");
    stub(ok());
    await send("bad id!");
    expect(calls[0].session).toBeNull();
});

const decide = (body: unknown, session: string | null = "srv-5", origin = "http://localhost:3000") => DECIDE(new Request("http://localhost:3000/api/ask/decision", { method: "POST", headers: { origin, "content-type": "application/json", ...(session === null ? {} : { "x-demo-session": session }) }, body: JSON.stringify(body) }));
const good = { proposal_id: "p-1_A", decision: "approve" };
const upstream = (status: number, code: string, extra = {}) => Response.json({ detail: { code, message: "internal", ...extra } }, { status, headers: { "x-demo-session": "srv-5" } });

test("the decision route forwards the session and exact body and returns the upstream id", async () => {
    stub(ok("srv-6"));
    const response = await decide({ ...good, extra: "dropped" });
    expect(calls).toEqual([{ url: "/demo/ask/decision", session: "srv-5", body: JSON.stringify(good) }]);
    expect(response.headers.get("x-demo-session")).toBe("srv-6");
});

test("the decision route rejects bad input and cross-origin without calling upstream", async () => {
    stub();
    expect((await decide({ ...good, decision: "maybe" })).status).toBe(400);
    expect((await decide({ ...good, proposal_id: "bad id!" })).status).toBe(400);
    expect((await decide(good, null)).status).toBe(400);
    expect((await decide(good, "bad id!")).status).toBe(400);
    expect((await decide(good, "srv-5", "https://untrusted.example")).status).toBe(403);
    expect(calls).toEqual([]);
});

test("decision errors keep their status, code and safe message", async () => {
    for (const [status, code, message] of [[404, "proposal_not_found", "This proposal is unknown or has expired."], [409, "proposal_decided", "This proposal was already decided."], [410, "proposal_expired", "This proposal expired. Ask again."]] as const) {
        stub(upstream(status, code));
        const response = await decide(good);
        expect(response.status).toBe(status);
        expect((await response.json()).detail).toEqual({ code, message });
        expect(response.headers.get("x-demo-session")).toBe("srv-5");
    }
});

test("decision_pending forwards a valid proposal and drops an invalid one", async () => {
    const proposal = { id: "p-1", action: "refresh_map", description: "Refresh the map." };
    stub(upstream(409, "decision_pending", { proposal }), upstream(409, "decision_pending", { proposal: { ...proposal, action: "drop_table" } }));
    const valid = await proxyStream({ question: "hi" }, "srv-5");
    expect(valid.status).toBe(409);
    expect((await valid.json()).detail).toEqual({ code: "decision_pending", message: "Approve or reject the proposed action first.", proposal });
    expect((await (await proxyStream({ question: "hi" }, "srv-5")).json()).detail.proposal).toBeUndefined();
});
