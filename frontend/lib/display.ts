export const utc = (seconds: number | null) => seconds === null ? "Unknown" : new Date(seconds * 1000).toISOString().slice(11, 19);
export const utcIso = (iso: string) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : d.toISOString().slice(11, 16); };
export const deg = (v: number | null | undefined, digits = 3) => typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits) : "—";
export const track = (v: number | null) => typeof v === "number" && Number.isFinite(v) ? `${String(Math.round(((v % 360) + 360) % 360)).padStart(3, "0")}°` : "None";
export const name = (o: { callsign: string | null; icao24: string }) => o.callsign?.trim() || o.icao24;
