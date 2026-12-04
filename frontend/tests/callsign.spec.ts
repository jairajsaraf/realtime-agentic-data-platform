import { test, expect } from "@playwright/test";
import { callsignGroup, groupAircraft } from "../lib/callsign";
import airlines from "../lib/airlines.json";

const n = { UAL: "United Airlines" };

test("a padded lowercase callsign trims, upper-cases and takes the airline name", () => {
  expect(callsignGroup(" ual123 ", n).label).toBe("United Airlines · UAL");
});
test("the default names file resolves real airline names", () => {
  expect(callsignGroup("UAL1").label).toBe("United Airlines · UAL");
  expect(callsignGroup("DAL1").label).toBe("Delta Air Lines · DAL");
});
test("an unknown prefix falls back to the code", () => {
  expect(callsignGroup("UAL123", {}).label).toBe("ICAO Prefix UAL");
});
test("flight number length: five characters after the prefix is a prefix group, six is other", () => {
  expect(callsignGroup("UAL12345", {}).kind).toBe("prefix");
  expect(callsignGroup("UAL123456", {}).kind).toBe("other");
});
test("registration-like, bare prefix and demo callsigns are other", () => {
  for (const c of ["N123AB", "UAL", "DEMO03", "123ABC"]) {
    const g = callsignGroup(c, n);
    expect(g.kind).toBe("other");
    expect(g.label).toBe("Other Callsigns");
  }
});
test("empty callsigns are none", () => {
  for (const c of [null, "", "   "]) {
    const g = callsignGroup(c, n);
    expect(g.kind).toBe("none");
    expect(g.key).toBe("none");
    expect(g.label).toBe("No Callsign");
  }
});
test("groups order by count then code, then other, then none; input order holds inside a group", () => {
  const items = ["AAL1", "UAL1", "UAL2", "N1", "", "BAW1", "AAL2", "AAL3"].map((callsign, i) => ({ i, observation: { callsign } }));
  const groups = groupAircraft(items, {});
  expect(groups.map((g) => g.group.key)).toEqual(["prefix:AAL", "prefix:UAL", "prefix:BAW", "other", "none"]);
  expect(groups[1].items.map((x) => x.observation.callsign)).toEqual(["UAL1", "UAL2"]);
});
test("the airline snapshot is well formed", () => {
  const names = Object.keys(airlines.names);
  expect(names.every((k) => /^[A-Z]{3}$/.test(k))).toBe(true);
  expect(Object.values(airlines.names).every((v) => v.length > 0)).toBe(true);
  expect(airlines.source.kept).toBe(names.length);
  expect(airlines.source.rows).toBeGreaterThanOrEqual(airlines.source.kept);
});
