import { useSyncExternalStore } from "react";

export type ThemeMode = "light" | "dark";
import { THEME_KEY } from "./theme-script";
import { themeScript } from "./theme-script";
export { THEME_KEY, themeScript };

function subscribe(onChange: () => void) {
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-mode"] });
  return () => observer.disconnect();
}

export function useThemeMode(): ThemeMode {
  return useSyncExternalStore(
    subscribe,
    () => (document.documentElement.getAttribute("data-mode") === "dark" ? "dark" : "light"),
    () => "light",
  );
}

export function setThemeMode(mode: ThemeMode) {
  const root = document.documentElement;
  root.setAttribute("data-mode", mode);
  root.setAttribute("data-chosen", ""); // a choice made in this page stops the OS listener from overriding it
  try { localStorage.setItem(THEME_KEY, mode); } catch { /* blocked storage: the choice lasts for this page only */ }
}
