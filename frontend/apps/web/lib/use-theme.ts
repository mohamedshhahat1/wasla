"use client";

import { useCallback, useEffect, useState } from "react";

import {
  applyThemeChoice,
  clearThemeChoice,
  effectiveTheme,
  readThemeChoice,
  writeThemeChoice,
} from "@wasla/session";

export type ThemeSetting = "light" | "dark" | "system";

const CHANGED = "wasla-theme-changed";

/**
 * The theme as the page shows it and as it was chosen (ADR-206). Read after mount, so the
 * server's and the browser's first render agree; every control on the page follows a change.
 */
export function useTheme() {
  const [state, setState] = useState<{ dark: boolean; setting: ThemeSetting }>({
    dark: false,
    setting: "system",
  });
  useEffect(() => {
    const read = () =>
      setState({ dark: effectiveTheme() === "dark", setting: readThemeChoice() ?? "system" });
    // The choice is every tab's: one made in another tab is shown here too.
    const readFromOtherTab = () => {
      applyThemeChoice();
      read();
    };
    // With no choice the page follows the system by itself (tokens.css); its controls must too.
    const system =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;
    read();
    window.addEventListener(CHANGED, read);
    window.addEventListener("storage", readFromOtherTab);
    system?.addEventListener("change", read);
    return () => {
      window.removeEventListener(CHANGED, read);
      window.removeEventListener("storage", readFromOtherTab);
      system?.removeEventListener("change", read);
    };
  }, []);
  const choose = useCallback((setting: ThemeSetting) => {
    if (setting === "system") clearThemeChoice();
    else writeThemeChoice(setting);
    window.dispatchEvent(new Event(CHANGED));
  }, []);
  return { ...state, choose };
}
