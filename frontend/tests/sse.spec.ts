import { test, expect } from "@playwright/test";
import { sseParser } from "../lib/sse";
type Ev = [string, string];
const run = (chunks: string[], final = true) => { const out: Ev[] = []; const feed = sseParser((k, d) => out.push([k, d])); chunks.forEach((c, i) => feed(c, final && i === chunks.length - 1)); return out; };
const sample = "event: a\r\ndata: one\r\n\r\n: ping\r\ndata: x\ndata:y\r\r\nevent: b\ndata: z\n\n";
const expected: Ev[] = [["a", "one"], ["message", "x\ny"], ["b", "z"]];
test("\n, \r\n and lone \r line endings", () => {
  for (const nl of ["\n", "\r\n", "\r"]) expect(run([`event: e${nl}data: d${nl}${nl}`])).toEqual([["e", "d"]]);
});
test("split at every byte position gives the same events as whole", () => {
  expect(run([sample])).toEqual(expected);
  for (let i = 0; i <= sample.length; i++) expect(run([sample.slice(0, i), sample.slice(i)])).toEqual(expected);
});
test("multi-line data, optional leading space, field without colon", () => {
  expect(run(["data: a\ndata:b\ndata\n\n"])).toEqual([["message", "a\nb\n"]]);
  expect(run(["data:  two\n\n"])).toEqual([["message", " two"]]);
});
test("comments ignored, no-data frame not dispatched, event resets", () => {
  expect(run([": ping\n\nevent: x\n\n"])).toEqual([]);
  expect(run(["event: x\ndata: 1\n\ndata: 2\n\n"])).toEqual([["x", "1"], ["message", "2"]]);
});
test("final frame without blank line only dispatched when final", () => {
  expect(run(["data: tail"], false)).toEqual([]);
  expect(run(["data: tail"], true)).toEqual([["message", "tail"]]);
});
