import { test, expect } from "@playwright/test";
import { deriveAircraft, trail, type Observation, type MapFrame } from "../lib/map-data";
const row = (over: Partial<Observation> = {}): Observation => ({ icao24: "f00001", callsign: "DEMO01", latitude: 51, longitude: 1, true_track: 90, time_position: 100, last_contact: 100, event_time: new Date(100000).toISOString(), ingest_time: new Date(100000).toISOString(), source_name: "opensky_synthetic_demo", ...over });
const frame = (observations: Observation[], over: Partial<MapFrame> = {}): MapFrame => ({ snapshot_id: "6939771386946905263", mode: "synthetic", window: { start: "", end: "" }, partial: false, observations, ...over });
test("newer missing position suppresses marker, exact snapshot stays a string", () => { const f = frame([row(), row({ last_contact: 200, latitude: null })]); expect(deriveAircraft(f).aircraft).toHaveLength(0); expect(f.snapshot_id).toBe("6939771386946905263"); });
test("location freshness uses position time, not contact time", () => { const result = deriveAircraft(frame([row({ last_contact: 9999 })], { mode: "opensky" }), 200000); expect(result.aircraft[0].freshness).toBe("stale"); expect(deriveAircraft(frame([row()], { mode: "opensky", partial: true }), 100000).aircraft[0].freshness).toBe("historical"); });
test("trails split gaps, conflicts and antimeridian; duplicate samples collapse", () => { const a = row(), b = row({ time_position: 110, longitude: 2 }), c = row({ time_position: 300, longitude: 3 }), d = row({ time_position: 310, longitude: 4 }); expect(trail([d, a, b, a, c])).toEqual([[[51, 1], [51, 2]], [[51, 3], [51, 4]]]); expect(trail([a, row({ longitude: 8 }), b])).toEqual([]); expect(trail([row({ longitude: 179 }), row({ longitude: -179, time_position: 110 })])).toEqual([]); });
test("marker cap follows reduction and is disclosed", () => { const rows = Array.from({ length: 201 }, (_, i) => row({ icao24: String(i) })); const result = deriveAircraft(frame(rows)); expect(result.aircraft).toHaveLength(200); expect(result.markerLimited).toBe(true); expect(result.observedAircraft).toBe(201); });
test("unknown position time and future times never claim freshness", () => { for (const time_position of [null, 500])
    expect(deriveAircraft(frame([row({ time_position, true_track: null })], { mode: "opensky" }), 200000).aircraft[0].freshness).toBe("unknown"); });
test("invalid intermediate samples break the trail instead of bridging", () => { expect(trail([row(), row({ time_position: 110, latitude: null }), row({ time_position: 120, longitude: 3 })])).toEqual([]); expect(deriveAircraft(frame([row({ latitude: 999 })])).aircraft).toEqual([]); });
test("newest row tie-breaks use event time then ingest time", () => { const newer = row({ event_time: new Date(150000).toISOString(), longitude: 2 }); expect(deriveAircraft(frame([newer, row()])).aircraft[0].observation.longitude).toBe(2); const conflict = row({ longitude: 3 }); expect(deriveAircraft(frame([row(), conflict])).aircraft).toEqual([]); });

test('proxy transport guards and bounded byte reads', async () => {
  const {proxy, boundedText} = await import('../lib/proxy');
  const oldFetch = globalThis.fetch;
  const oldUrl = process.env.RTDP_DEMO_BACKEND_URL, oldToken = process.env.RTDP_DEMO_SERVICE_TOKEN;
  process.env.RTDP_DEMO_BACKEND_URL = 'https://backend.example'; process.env.RTDP_DEMO_SERVICE_TOKEN = 'test-only';
  try {
    globalThis.fetch = async (url, init) => {
      expect(String(url)).toBe('https://backend.example/demo/map');
      expect((init?.headers as Record<string,string>).Authorization).toBe('Bearer test-only');
      expect(init?.redirect).toBe('error');
      return new Response('{"tool_events":[{"data":{"snapshot_id":9007199254740993}}]}', {headers: {'Content-Type': 'application/json'}});
    };
    expect(await (await proxy('map')).text()).toContain('"snapshot_id":9007199254740993');
    await expect(boundedText(new Response('ééé'), 5)).rejects.toThrow('body_limit');
    process.env.RTDP_DEMO_BACKEND_URL = 'https://user:secret@backend.example';
    expect((await proxy('map')).status).toBe(503);
  } finally {
    globalThis.fetch = oldFetch;
    if (oldUrl === undefined) delete process.env.RTDP_DEMO_BACKEND_URL; else process.env.RTDP_DEMO_BACKEND_URL = oldUrl;
    if (oldToken === undefined) delete process.env.RTDP_DEMO_SERVICE_TOKEN; else process.env.RTDP_DEMO_SERVICE_TOKEN = oldToken;
  }
});

test('ask route requires Origin and rejects chunked oversize bodies', async () => {
  const {POST} = await import('../app/api/ask/route');
  const ask = (headers: Record<string, string>, body: BodyInit) => POST(new Request('http://127.0.0.1:3000/api/ask', {method: 'POST', headers: {host: '127.0.0.1:3000', ...headers}, body, duplex: 'half'} as RequestInit));
  expect((await ask({}, JSON.stringify({question: 'hello'}))).status).toBe(403);
  const chunk = new TextEncoder().encode('é'.repeat(2500)); // 5000 bytes but 2500 characters
  const chunked = new ReadableStream({start(c) { for (let i = 0; i < 4; i++) c.enqueue(chunk); c.close(); }});
  expect((await ask({origin: 'http://127.0.0.1:3000'}, chunked)).status).toBe(413);
});

test('proxy keeps a busy map refresh distinct from an unavailable backend', async () => {
  const {proxy} = await import('../lib/proxy');
  const oldFetch = globalThis.fetch;
  process.env.RTDP_DEMO_BACKEND_URL = 'https://backend.example'; process.env.RTDP_DEMO_SERVICE_TOKEN = 'test-only';
  try {
    for (const [code, message] of [['refresh_busy', /in progress/], ['constructor', /starting or unavailable/]] as const) {
      globalThis.fetch = async () => Response.json({detail: {code}}, {status: 503});
      expect((await (await proxy('map')).json()).detail.message).toMatch(message);
    }
  } finally {
    globalThis.fetch = oldFetch; delete process.env.RTDP_DEMO_BACKEND_URL; delete process.env.RTDP_DEMO_SERVICE_TOKEN;
  }
});

test('production ask route fails closed without a configured workspace origin', async () => {
  const {POST} = await import('../app/api/ask/route');
  const env = process.env as Record<string, string | undefined>;
  const old = {mode: env.NODE_ENV, origin: env.RTDP_WORKSPACE_ORIGIN};
  const set = (key: string, value: string | undefined) => { if (value === undefined) delete env[key]; else env[key] = value; };
  const ask = () => POST(new Request('http://127.0.0.1:3000/api/ask', {method: 'POST', headers: {host: '127.0.0.1:3000', origin: 'http://127.0.0.1:3000'}, body: JSON.stringify({question: ' '})}));
  try {
    env.NODE_ENV = 'production';
    for (const value of [undefined, '', '  ']) {
      set('RTDP_WORKSPACE_ORIGIN', value);
      const response = await ask();
      expect(response.status).toBe(403);
      expect(await response.text()).not.toMatch(/RTDP_|NODE_ENV|undefined/);
    }
    set('RTDP_WORKSPACE_ORIGIN', 'http://127.0.0.1:3000');
    expect((await ask()).status).toBe(400); // past the origin check; the blank question is rejected
    set('RTDP_WORKSPACE_ORIGIN', undefined);
    for (const mode of ['development', 'test']) { env.NODE_ENV = mode; expect((await ask()).status).toBe(400); }
  } finally {
    set('NODE_ENV', old.mode); set('RTDP_WORKSPACE_ORIGIN', old.origin);
  }
});

test("trails are drawn only for the selected aircraft", () => {
  const f = frame([row({ icao24: "a" }), row({ icao24: "a", time_position: 110, longitude: 2, last_contact: 110 }), row({ icao24: "b" }), row({ icao24: "b", time_position: 110, longitude: 2, last_contact: 110 })]);
  expect(deriveAircraft(f, 200000, null).aircraft.every(x => x.segments.length === 0)).toBe(true);
  const sel = deriveAircraft(f, 200000, "b").aircraft;
  expect(sel.find(x => x.observation.icao24 === "b")!.segments.length).toBe(1);
  expect(sel.find(x => x.observation.icao24 === "a")!.segments.length).toBe(0);
});
