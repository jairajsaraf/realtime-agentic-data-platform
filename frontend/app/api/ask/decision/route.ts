import { proxy, problem, boundedText, originProblem, SESSION_ID } from "../../../../lib/proxy";
export const maxDuration = 300;
export async function POST(request: Request) {
    const forbidden = originProblem(request);
    if (forbidden) return forbidden;
    if (Number(request.headers.get("content-length") ?? 0) > 16000)
        return problem(413, "Decision is too large.");
    try {
        const raw = await boundedText(request, 16000);
        if (raw.length > 16000)
            return problem(413, "Decision is too large.");
        const value = JSON.parse(raw);
        if (typeof value?.proposal_id !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(value.proposal_id) || !["approve", "reject"].includes(value.decision))
            return problem(400, "Invalid decision.");
        const session = request.headers.get("x-demo-session") ?? "";
        if (!SESSION_ID.test(session))
            return problem(400, "Start a new conversation.");
        return proxy("ask/decision", { proposal_id: value.proposal_id, decision: value.decision }, session);
    }
    catch (error) {
        if (error instanceof Error && error.message === "body_limit") return problem(413, "Decision is too large.");
        return problem(400, "Enter a valid decision.");
    }
}
