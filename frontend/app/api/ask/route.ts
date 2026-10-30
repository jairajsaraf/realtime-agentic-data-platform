import { proxy, problem } from "../../../lib/proxy";
export const maxDuration = 300;
export async function POST(request: Request) {
    const origin = request.headers.get("origin");
    if (origin && origin !== new URL(request.url).origin)
        return problem(403, "This request must originate from the workspace.");
    if (Number(request.headers.get("content-length") ?? 0) > 16000)
        return problem(413, "Question is too large.");
    try {
        const raw = await request.text();
        if (raw.length > 16000)
            return problem(413, "Question is too large.");
        const value = JSON.parse(raw);
        if (typeof value.question !== "string" || !value.question.trim() || value.question.trim().length > 2000)
            return problem(400, "Enter a question of at most 2,000 characters.");
        return proxy("ask", { question: value.question.trim() });
    }
    catch {
        return problem(400, "Enter a valid question.");
    }
}
