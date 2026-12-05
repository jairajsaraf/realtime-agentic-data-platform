export const NOT_REPORTED = "Not reported";
type N = number | null | undefined;
const ok = (v: N): v is number => typeof v === "number" && Number.isFinite(v);
const int = (v: number) => (Math.round(v) || 0).toLocaleString("en-US");

export const feet = (m: N) => ok(m) ? `${int(m * 3.28084)} ft` : NOT_REPORTED;
export const knots = (ms: N) => ok(ms) ? `${int(ms * 1.943844)} kt` : NOT_REPORTED;

export function verticalRate(ms: N): { text: string; trend: "Climbing" | "Descending" | "Level" | null } {
  if (!ok(ms)) return { text: NOT_REPORTED, trend: null };
  const fpm = Math.round(ms * 196.8504) || 0;
  const trend = fpm > 0 ? "Climbing" : fpm < 0 ? "Descending" : "Level";
  return { text: `${fpm > 0 ? "+" : ""}${fpm.toLocaleString("en-US")} ft/min`, trend };
}

// OpenSky REST docs, `category`. Aircraft-model examples are dropped so the card never implies a type.
const CATEGORIES = [
  "No information", "No emitter category information", "Light (under 15,500 lb)", "Small (15,500 to 75,000 lb)",
  "Large (75,000 to 300,000 lb)", "High vortex large", "Heavy (over 300,000 lb)", "High performance (over 5 g and 400 kt)",
  "Rotorcraft", "Glider or sailplane", "Lighter than air", "Parachutist or skydiver",
  "Ultralight, hang-glider or paraglider", "Reserved", "Unmanned aerial vehicle", "Space or trans-atmospheric vehicle",
  "Surface vehicle, emergency", "Surface vehicle, service", "Point obstacle (including tethered balloons)", "Cluster obstacle", "Line obstacle",
];
export const categoryLabel = (c: N) => ok(c) && Number.isInteger(c) && CATEGORIES[c] ? CATEGORIES[c] : NOT_REPORTED;

const SOURCES = ["ADS-B", "ASTERIX", "MLAT", "FLARM"];
export const positionSourceLabel = (p: N) => ok(p) && Number.isInteger(p) && SOURCES[p] ? SOURCES[p] : NOT_REPORTED;

// Whole seconds in the largest sensible units: "42 s", "3 min 5 s", "1 h 4 min", "36 days".
export function duration(s: number): string {
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min${s % 60 ? ` ${s % 60} s` : ""}`;
  if (s < 86400) return `${Math.floor(s / 3600)} h${Math.floor(s % 3600 / 60) ? ` ${Math.floor(s % 3600 / 60)} min` : ""}`;
  const d = Math.floor(s / 86400);
  return `${d} ${d === 1 ? "day" : "days"}`;
}
