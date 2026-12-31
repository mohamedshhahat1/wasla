import { describe, expect, it } from "vitest";

/** VQ-03: the colour-role measurement, on synthetic images whose shares are known. */
interface Shares {
  dominant: number;
  secondary: number;
  accent: number;
  status: number;
  textOther: number;
}
interface Module {
  loadPalette(): unknown[];
  classifier(palette: unknown[]): (r: number, g: number, b: number) => string;
  shares(image: { width: number; height: number; data: Uint8Array }, classify: unknown): Shares;
  screenProblems(name: string, shares: Shares): string[];
  averageProblems(
    rows: Array<{ name: string; shares: Shares }>,
    bands?: unknown,
    width?: string,
  ): {
    average: Shares;
    problems: string[];
  };
}

const script = new URL("../../../scripts/measure-colour-roles.mjs", import.meta.url).href;

/** A 100-pixel image painted in horizontal stripes: [hex, pixel count] in order. */
function image(stripes: Array<[string, number]>) {
  const data = new Uint8Array(100 * 4);
  let at = 0;
  for (const [hex, count] of stripes) {
    const n = parseInt(hex.slice(1), 16);
    for (let i = 0; i < count; i++, at++) {
      data.set([(n >> 16) & 255, (n >> 8) & 255, n & 255, 255], at * 4);
    }
  }
  expect(at).toBe(100);
  return { width: 10, height: 10, data };
}

describe("measure-colour-roles (VQ-03)", async () => {
  const mod = (await import(script)) as Module;
  const classify = mod.classifier(mod.loadPalette());

  it("classifies the token colours by role", () => {
    expect(classify(0xff, 0xff, 0xff)).toBe("dominant"); // surface-raised white
    expect(classify(0xee, 0xf1, 0xf5)).toBe("dominant"); // canvas
    expect(classify(0xfb, 0xfc, 0xfd)).toBe("dominant"); // card surface
    expect(classify(0x0c, 0x26, 0x4d)).toBe("secondary"); // the sidebar (brand)
    expect(classify(0xd0, 0xe2, 0xfe)).toBe("secondary"); // the current entry's pill
    expect(classify(0x09, 0x4a, 0xa3)).toBe("accent"); // primary
    expect(classify(0x1c, 0x5f, 0xc2)).toBe("accent"); // action
    expect(classify(0xb4, 0x23, 0x18)).toBe("status"); // danger
    expect(classify(0x2f, 0x74, 0xd6)).toBe("data"); // chart-1
    expect(classify(0x0e, 0x1e, 0x39)).toBe("text"); // text
    expect(classify(0x80, 0x00, 0x80)).toBe("other"); // a violet no token has
  });

  it("reads the theme's value, not a scoped override defined later", async () => {
    const { tokenColours } = (await import(script)) as {
      tokenColours: (css: string) => Record<string, string>;
    };
    const css = `@theme { --color-primary: #1c5fc2; } :root[data-app="console"] { --color-primary: #153e7d; }`;
    expect(tokenColours(css)["color-primary"]).toBe("#1c5fc2");
  });

  it("measures a 60 / 30 / 10 image as 60 / 30 / 10", () => {
    const s = mod.shares(
      image([
        ["#ffffff", 60],
        ["#122f5e", 30],
        ["#1c5fc2", 10],
      ]),
      classify,
    );
    expect([s.dominant, s.secondary, s.accent, s.status, s.textOther]).toEqual([60, 30, 10, 0, 0]);
    expect(mod.screenProblems("good-1280.png", s)).toEqual([]);
  });

  it("keeps text and unknown colours out of the role shares", () => {
    const s = mod.shares(
      image([
        ["#ffffff", 50],
        ["#122f5e", 20],
        ["#0a1a35", 20],
        ["#800080", 10],
      ]),
      classify,
    );
    expect(s.textOther).toBe(30);
    expect(s.dominant).toBeCloseTo(71.4, 1);
    expect(s.secondary).toBeCloseTo(28.6, 1);
  });

  it("fails an all-accent screen and a screen outside the hard limits", () => {
    const allAccent = mod.shares(image([["#1c5fc2", 100]]), classify);
    expect(mod.screenProblems("loud-1280.png", allAccent)).toEqual(
      expect.arrayContaining([
        expect.stringMatching(/^accent/),
        expect.stringMatching(/^dominant/),
      ]),
    );
    const red = mod.shares(
      image([
        ["#ffffff", 90],
        ["#b42318", 10],
      ]),
      classify,
    );
    expect(mod.screenProblems("calm-1280.png", red)).toEqual([expect.stringMatching(/^status/)]);
    expect(mod.screenProblems("form-error-1280.png", red)).toEqual([]);
  });

  it("checks the averages against each width's bands (ADR-206)", async () => {
    const { BANDS } = (await import(script)) as {
      BANDS: { average: Record<string, Record<string, [number, number]>> };
    };
    const mid = (width: string, role: string) => {
      const [lo, hi] = BANDS.average[width]![role]!;
      return (lo + hi) / 2;
    };
    for (const width of ["1280", "390"]) {
      const good = {
        dominant: mid(width, "dominant"),
        secondary: mid(width, "secondary"),
        accent: mid(width, "accent"),
        status: 0,
        textOther: 10,
      };
      expect(mod.averageProblems([{ name: "a.png", shares: good }], BANDS, width).problems).toEqual(
        [],
      );
      const flat = { dominant: 100, secondary: 0, accent: 0, status: 0, textOther: 10 };
      expect(
        mod.averageProblems([{ name: "b.png", shares: flat }], BANDS, width).problems,
      ).toHaveLength(3);
      const loud = { dominant: 50, secondary: 25, accent: 25, status: 0, textOther: 10 };
      expect(mod.averageProblems([{ name: "c.png", shares: loud }], BANDS, width).problems).toEqual(
        expect.arrayContaining([expect.stringMatching(/^average accent/)]),
      );
    }
  });
});
