"use client";

import { useCallback, useEffect, useState } from "react";

import {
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
    read();
    window.addEventListener(CHANGED, read);
    return () => window.removeEventListener(CHANGED, read);
  }, []);
  const choose = useCallback((setting: ThemeSetting) => {
    if (setting === "system") clearThemeChoice();
    else writeThemeChoice(setting);
    window.dispatchEvent(new Event(CHANGED));
  }, []);
  return { ...state, choose };
}
