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
      return problem([401, 429, 503, 502, 504].includes(upstream.status) ? upstream.status : 502);
    }
    if (Number(upstream.headers.get("content-length") ?? 0) > 4000000) return problem(502);
    const text = await upstream.text();
    if (text.length > 4000000) return problem(502);
    return Response.json(JSON.parse(text), { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    const timeout = error instanceof Error && ["TimeoutError", "AbortError"].includes(error.name);
    return problem(timeout ? 504 : 502);
  }
}
