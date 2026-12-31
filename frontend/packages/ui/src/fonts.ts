/**
 * Self-hosted fonts (OFL-1.1, DS-02, ADR-206): Geist and Geist Mono (variable, weights 100-900)
 * for Latin text, IBM Plex Sans Arabic (400 / 500 / 600 / 700) for Arabic. font-display: swap
 * (fontsource's default). The browser downloads a file only when the page uses a character of its
 * unicode-range; every file is served from the app's own origin (no font CDN - the CSP forbids one).
 */
import "@fontsource-variable/geist";
import "@fontsource-variable/geist-mono";
import "@fontsource/ibm-plex-sans-arabic/arabic-400.css";
import "@fontsource/ibm-plex-sans-arabic/arabic-500.css";
import "@fontsource/ibm-plex-sans-arabic/arabic-600.css";
import "@fontsource/ibm-plex-sans-arabic/arabic-700.css";

export const FONT_FILES = {
  families: ["Geist Variable", "Geist Mono Variable", "IBM Plex Sans Arabic"],
  weights: { latin: "100-900", arabic: [400, 500, 600, 700] },
  subsets: ["latin", "latin-ext", "arabic"],
  licence: "OFL-1.1",
} as const;
