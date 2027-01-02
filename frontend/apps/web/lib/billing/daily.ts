/**
 * The daily series for drawing (US-02). The API leaves out a day on which nothing happened; drawn
 * without it, two days a fortnight apart stand side by side. Every day of the window is given here,
 * the quiet ones as zero; a window with nothing in it is empty, and the screen says so.
 */
const DAY_MS = 24 * 60 * 60 * 1000;

export function everyDay(series: {
  window: { since: string; until: string };
  points: ReadonlyArray<{ day: string; quantity: number }>;
}): Array<{ day: string; value: number }> {
  const counted = new Map<string, number>();
  for (const point of series.points) {
    const day = point.day.slice(0, 10);
    counted.set(day, (counted.get(day) ?? 0) + point.quantity);
  }
  if (![...counted.values()].some((value) => value > 0)) return [];
  const out: Array<{ day: string; value: number }> = [];
  const last = Date.parse(series.window.until);
  // The window ends before `until`: one that ends at midnight does not hold the day it ends on.
  for (
    let at = Date.parse(`${series.window.since.slice(0, 10)}T00:00:00Z`);
    at < last;
    at += DAY_MS
  ) {
    const day = new Date(at).toISOString().slice(0, 10);
    out.push({ day, value: counted.get(day) ?? 0 });
  }
  return out;
}
