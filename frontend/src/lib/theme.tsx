import { useEffect } from "react";
import { useAuthOptional } from "./auth";

export type ThemeChoice = "light" | "dark" | "system";
const KEY = "opsiq.theme";

export function resolveTheme(choice: ThemeChoice): "light" | "dark" {
  if (choice === "system") return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  return choice;
}
export function applyTheme(choice: ThemeChoice) {
  document.documentElement.classList.toggle("dark", resolveTheme(choice) === "dark");
  try {
    localStorage.setItem(KEY, choice); // only a pre-login hint; the source of truth is the user's server-side preferences
  } catch {
    /* storage unavailable */
  }
}
export function storedTheme(): ThemeChoice {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "light" || v === "dark" || v === "system") return v;
  } catch {
    /* ignore */
  }
  return "system";
}

/** Theme from server-side user preferences, falling back to the local hint before sign-in. */
export function useTheme(): [ThemeChoice, (t: ThemeChoice) => void] {
  const auth = useAuthOptional();
  const choice: ThemeChoice = (auth?.me.preferences?.theme as ThemeChoice) ?? storedTheme();
  useEffect(() => {
    applyTheme(choice);
    if (choice !== "system") return;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const fn = () => applyTheme("system");
    mq.addEventListener("change", fn);
    return () => mq.removeEventListener("change", fn);
  }, [choice]);
  return [
    choice,
    (t) => {
      applyTheme(t);
      auth?.setPref("theme", t);
    },
  ];
}
