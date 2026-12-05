"use client";
import { setThemeMode, useThemeMode } from "../lib/theme";

export default function ThemeToggle() {
  const mode = useThemeMode();
  return <button type="button" className="button" aria-pressed={mode === "dark"} onClick={() => setThemeMode(mode === "dark" ? "light" : "dark")}>Dark mode</button>;
}
