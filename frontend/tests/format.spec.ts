import { test, expect } from "@playwright/test";
import { feet, knots, verticalRate, categoryLabel, positionSourceLabel } from "../lib/format";

test("unit helpers", () => {
  expect(feet(10000)).toBe("32,808 ft");
  expect(knots(250)).toBe("486 kt");
  expect(verticalRate(5.08)).toEqual({ text: "+1,000 ft/min", trend: "Climbing" });
  expect(verticalRate(-5.08)).toEqual({ text: "-1,000 ft/min", trend: "Descending" });
  expect(verticalRate(0).trend).toBe("Level");
  expect(verticalRate(null)).toEqual({ text: "Not reported", trend: null });
  expect(categoryLabel(4).startsWith("Large")).toBe(true);
  expect(categoryLabel(5)).toBe("High vortex large");
  expect(categoryLabel(null)).toBe("Not reported");
  expect(categoryLabel(99)).toBe("Not reported");
  expect(positionSourceLabel(2)).toBe("MLAT");
  expect(feet(undefined)).toBe("Not reported");
  expect(feet(-0.1)).toBe("0 ft");
  expect(verticalRate(-0.001)).toEqual({ text: "0 ft/min", trend: "Level" });
  expect(categoryLabel(7)).toContain("over 5 g and 400 kt");
  expect(categoryLabel(18)).toContain("including tethered balloons");
  expect(knots(NaN)).toBe("Not reported");
});
