/**
 * The viewer's display preferences (ADR-206): the one file of the session package allowed to
 * touch web storage (STORAGE_ALLOW_FILES). It keeps the light / dark choice in localStorage under
 * a key that never holds a token - nothing about the session, the account or the workspace. With
 * no choice stored the theme follows the system (prefers-color-scheme, in tokens.css).
 */

export type ThemeChoice = "light" | "dark";

export const THEME_KEY = "wasla.theme";

/** Storage blocked (private mode, a policy) reads as "no choice": the system decides. */
function store(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

/** The stored choice, or null when the theme follows the system. */
export function readThemeChoice(): ThemeChoice | null {
  try {
    const value = store()?.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

/** The theme the page shows now: the stored choice, else the system's. */
export function effectiveTheme(): ThemeChoice {
  const choice = readThemeChoice();
  if (choice) return choice;
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return "light";
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/** Puts the stored choice on <html data-theme>; without one the attribute is removed. */
export function applyThemeChoice(): void {
  if (typeof document === "undefined") return;
  const choice = readThemeChoice();
  if (choice) document.documentElement.dataset["theme"] = choice;
  else delete document.documentElement.dataset["theme"];
}

/** Stores a choice and shows it at once. */
export function writeThemeChoice(choice: ThemeChoice): void {
  try {
    store()?.setItem(THEME_KEY, choice);
  } catch {
    // Not stored: the choice holds for this page only.
  }
  if (typeof document !== "undefined") document.documentElement.dataset["theme"] = choice;
}

/** Forgets the choice: the theme follows the system again. */
export function clearThemeChoice(): void {
  try {
    store()?.removeItem(THEME_KEY);
  } catch {
    // Nothing was stored.
  }
  if (typeof document !== "undefined") delete document.documentElement.dataset["theme"];
}
