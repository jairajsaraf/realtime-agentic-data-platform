import { proxy, proxyStream, problem, boundedText, SESSION_ID } from "../../../lib/proxy";
export const maxDuration = 300;
export async function POST(request: Request) {
    const origin = request.headers.get("origin");
    const configuredOrigin = process.env.RTDP_WORKSPACE_ORIGIN?.trim().replace(/\/+$/, "");
    if (!configuredOrigin && process.env.NODE_ENV === "production")
        return problem(403, "This request must originate from the workspace.");
    const expectedOrigin = configuredOrigin || `${new URL(request.url).protocol}//${request.headers.get("host") ?? new URL(request.url).host}`;
    if (!origin || origin !== expectedOrigin)
        return problem(403, "This request must originate from the workspace.");
    if (Number(request.headers.get("content-length") ?? 0) > 16000)
        return problem(413, "Question is too large.");
    try {
        const raw = await boundedText(request, 16000);
        if (raw.length > 16000)
            return problem(413, "Question is too large.");
        const value = JSON.parse(raw);
        if (typeof value.question !== "string" || !value.question.trim() || value.question.trim().length > 2000)
            return problem(400, "Enter a question of at most 2,000 characters.");
        const body = { question: value.question.trim() };
        const id = request.headers.get("x-demo-session") ?? "", session = SESSION_ID.test(id) ? id : undefined;
        return (request.headers.get("accept") ?? "").includes("text/event-stream") ? proxyStream(body, session) : proxy("ask", body, session);
    }
    catch (error) {
        if (error instanceof Error && error.message === "body_limit") return problem(413, "Question is too large.");
        return problem(400, "Enter a valid question.");
    }
}
