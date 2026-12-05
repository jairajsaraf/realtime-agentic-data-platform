export interface Status {
    status: string;
    mode: string;
    model_configured: boolean;
    busy: boolean;
}
export interface Proposal {
    id: string;
    action: string;
    description: string;
}
export interface Answer {
    answer: string;
    complete: boolean;
    error: string | null;
    turns: number;
    tokens: number | null;
    provenance: {
        endpoint: string;
        snapshot_id: string | null;
    }[];
    tool_events: {
        event: string;
        data: unknown;
    }[];
    proposal?: Proposal | null;
}
export const validProposal = (p: any): Proposal | null => p && typeof p.id === "string" && typeof p.action === "string" && typeof p.description === "string" ? { id: p.id, action: p.action, description: p.description } : null;
export async function reply<T>(response: Response): Promise<T> {
    let body: any;
    try { body = await response.json(); } catch { throw new Error("The backend returned an invalid response."); }
    if (!response.ok) throw new Error(body?.detail?.message ?? "The backend is unavailable.");
    if (!body || typeof body !== "object") throw new Error("Invalid backend response.");
    if (response.url.endsWith("/api/map") && (!Array.isArray(body.observations) || !body.window || !["synthetic", "opensky"].includes(body.mode) || typeof body.partial !== "boolean" || (body.snapshot_id !== null && typeof body.snapshot_id !== "string") || body.observations.some((o: any) => !o || typeof o.icao24 !== "string" || typeof o.last_contact !== "number"))) throw new Error("Invalid map response.");
    if (/\/api\/ask(\/decision)?$/.test(response.url) && (typeof body.answer !== "string" || !Array.isArray(body.provenance) || !Array.isArray(body.tool_events))) throw new Error("Invalid agent response.");
    return body;
}
