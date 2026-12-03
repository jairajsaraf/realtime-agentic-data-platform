const messages: Record<number, string> = {
  401: "The demo connection is not authorized.",
  429: "The agent is busy or cooling down. Please try again shortly.",
  503: "The backend is starting or unavailable.",
  502: "The model or backend could not complete this request.",
  504: "The request timed out. It has not been retried.",
  409: "This conversation reached its question limit. Start a new conversation.",
};
const PROPOSAL_ID = /^[A-Za-z0-9_-]{1,64}$/;
export const SESSION_ID = /^[A-Za-z0-9_-]{1,128}$/;
// The proxy never invents ids: it only echoes a well-formed id the backend issued.
const sessionHeaders = (upstream: Response): Record<string, string> => { const id = upstream.headers.get("x-demo-session"); return id && SESSION_ID.test(id) ? { "X-Demo-Session": id } : {}; };

export function problem(status: number, message = messages[status] ?? "The request could not be completed.", extra: Record<string, string> = {}, detail: Record<string, unknown> = {}) {
  return Response.json({ detail: { code: String(status), message, ...detail } }, {
    status,
    headers: { "Cache-Control": "no-store", ...extra },
  });
}

// Same-origin check shared by the POST routes: the 403 problem, or null when the request comes from the workspace.
export function originProblem(request: Request) {
  const origin = request.headers.get("origin");
  const configuredOrigin = process.env.RTDP_WORKSPACE_ORIGIN?.trim().replace(/\/+$/, "");
  if (!configuredOrigin && process.env.NODE_ENV === "production") return problem(403, "This request must originate from the workspace.");
  const expectedOrigin = configuredOrigin || `${new URL(request.url).protocol}//${request.headers.get("host") ?? new URL(request.url).host}`;
  return !origin || origin !== expectedOrigin ? problem(403, "This request must originate from the workspace.") : null;
}

export async function boundedText(response: Response | Request, limit: number) {
  const reader = response.body?.getReader();
  if (!reader) return "";
  const chunks: Uint8Array[] = []; let total = 0;
  try {
    while (true) {
      const {value, done} = await reader.read(); if (done) break;
      total += value.byteLength;
      if (total > limit) { await reader.cancel(); throw new Error("body_limit"); }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const bytes = new Uint8Array(total); let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
  return new TextDecoder().decode(bytes);
}

function config(): { base: URL; token: string } | Response {
  let base: URL;
  try {
    base = new URL(process.env.RTDP_DEMO_BACKEND_URL ?? "");
    const localHttp = base.protocol === "http:"
      && ["localhost", "127.0.0.1", "[::1]"].includes(base.hostname);
    if (base.username || base.password || base.search || base.hash
      || base.pathname !== "/" || (base.protocol !== "https:" && !localHttp)) {
      return problem(503);
    }
  } catch {
    return problem(503);
  }
  const token = process.env.RTDP_DEMO_SERVICE_TOKEN;
  if (!token) return problem(503);
  return { base, token };
}

function call({ base, token }: { base: URL; token: string }, path: string, body: Record<string, string> | undefined, accept: string, session?: string) {
  return fetch(new URL(`/demo/${path}`, base), {
    method: body ? "POST" : "GET",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: accept,
      ...(session ? { "X-Demo-Session": session } : {}),
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(240000),
  });
}

async function failure(upstream: Response) {
  const safeErrors: Record<string, string> = {
    unconfigured: "Agent model or demo access is not configured.",
    busy: "The agent is busy. Try again shortly.",
    cooldown: "Wait before asking another question.",
    quota: "The demo hourly request budget is exhausted.",
    refresh_busy: "A map refresh is already in progress. Try again shortly.",
    invalid_question: "Enter a question of at most 2,000 characters.",
    timeout: "The model request timed out.",
    conversation_full: messages[409],
    decision_pending: "Approve or reject the proposed action first.",
    proposal_not_found: "This proposal is unknown or has expired.",
    proposal_decided: "This proposal was already decided.",
    proposal_expired: "This proposal expired. Ask again.",
  };
  try {
    const body = JSON.parse(await boundedText(upstream, 16000));
    const code = body.detail?.code, p = body.detail?.proposal;
    if (Object.hasOwn(safeErrors, code)) {
      const ok = code === "decision_pending" && p && typeof p.id === "string" && PROPOSAL_ID.test(p.id) && p.action === "refresh_map" && typeof p.description === "string" && p.description.length <= 500;
      return problem(upstream.status, safeErrors[code], sessionHeaders(upstream), { code, ...(ok ? { proposal: { id: p.id, action: p.action, description: p.description } } : {}) });
    }
  } catch { /* Gateway responses may not be JSON. */ }
  return problem([401, 404, 409, 410, 429, 503, 502, 504].includes(upstream.status) ? upstream.status : 502, undefined, sessionHeaders(upstream));
}

function caught(error: unknown) {
  const timeout = error instanceof Error && ["TimeoutError", "AbortError"].includes(error.name);
  return problem(timeout ? 504 : 502);
}

async function json(upstream: Response) {
  if (!upstream.ok) return failure(upstream);
  if (Number(upstream.headers.get("content-length") ?? 0) > 4000000) return problem(502);
  const text = await boundedText(upstream, 4000000);
  if (text.length > 4000000) return problem(502);
  JSON.parse(text); // reject non-JSON; forward the exact text so 64-bit numbers keep every digit
  return new Response(text, { headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...sessionHeaders(upstream) } });
}

export async function proxy(path: "status" | "map" | "ask" | "ask/decision", body?: Record<string, string>, session?: string) {
  const cfg = config();
  if (cfg instanceof Response) return cfg;
  try {
    return await json(await call(cfg, path, body, "application/json", session));
  } catch (error) {
    return caught(error);
  }
}

// Streams /demo/ask/stream; an older backend without the route (404) falls back to /demo/ask.
export async function proxyStream(body: { question: string }, session?: string) {
  const cfg = config();
  if (cfg instanceof Response) return cfg;
  try {
    const upstream = await call(cfg, "ask/stream", body, "text/event-stream", session);
    if (upstream.status === 404) { await upstream.body?.cancel(); return await json(await call(cfg, "ask", body, "application/json", session)); }
    if (!upstream.ok) return failure(upstream);
    if (!upstream.body || !(upstream.headers.get("content-type") ?? "").startsWith("text/event-stream")) return problem(502);
    let total = 0;
    const cap = new TransformStream<Uint8Array, Uint8Array>({ transform(chunk, controller) {
      total += chunk.byteLength;
      if (total > 4000000) controller.error(new Error("body_limit")); else controller.enqueue(chunk);
    } });
    return new Response(upstream.body.pipeThrough(cap), { headers: { "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no", ...sessionHeaders(upstream) } });
  } catch (error) {
    return caught(error);
  }
}
