const messages: Record<number, string> = {
  401: "The demo connection is not authorized.",
  429: "The agent is busy or cooling down. Please try again shortly.",
  503: "The backend is starting or unavailable.",
  502: "The model or backend could not complete this request.",
  504: "The request timed out. It has not been retried.",
};

export function problem(status: number, message = messages[status] ?? "The request could not be completed.") {
  return Response.json({ detail: { code: String(status), message } }, {
    status,
    headers: { "Cache-Control": "no-store" },
  });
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

export async function proxy(path: "status" | "map" | "ask", body?: { question: string }) {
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

  try {
    const upstream = await fetch(new URL(`/demo/${path}`, base), {
      method: body ? "POST" : "GET",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/json",
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(240000),
    });
    if (!upstream.ok) {
      const safeErrors: Record<string, string> = {
        unconfigured: "Agent model or demo access is not configured.",
        busy: "The agent is busy. Try again shortly.",
        cooldown: "Wait before asking another question.",
        quota: "The demo hourly request budget is exhausted.",
        refresh_busy: "A map refresh is already in progress. Try again shortly.",
        invalid_question: "Enter a question of at most 2,000 characters.",
        timeout: "The model request timed out.",
      };
      try {
        const body = JSON.parse(await boundedText(upstream, 16000));
        if (Object.hasOwn(safeErrors, body.detail?.code)) return problem(upstream.status, safeErrors[body.detail.code]);
      } catch { /* Gateway responses may not be JSON. */ }
      return problem([401, 429, 503, 502, 504].includes(upstream.status) ? upstream.status : 502);
    }
    if (Number(upstream.headers.get("content-length") ?? 0) > 4000000) return problem(502);
    const text = await boundedText(upstream, 4000000);
    if (text.length > 4000000) return problem(502);
    JSON.parse(text); // reject non-JSON; forward the exact text so 64-bit numbers keep every digit
    return new Response(text, { headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
  } catch (error) {
    const timeout = error instanceof Error && ["TimeoutError", "AbortError"].includes(error.name);
    return problem(timeout ? 504 : 502);
  }
}
