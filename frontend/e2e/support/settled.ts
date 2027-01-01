import { errors, expect, type Page } from "@playwright/test";

/** Frames in a row the page must hold still for. */
const STILL_FRAMES = 5;

/**
 * Until nothing is part-way through appearing: the page itself there, by its heading or, for a
 * conversation on a phone, which has none, by its mark (a page still asking who
 * is signed in holds only "Loading": nothing moves on it, and its content fades in later, under the
 * scan - Firefox, run 53192275482), no finite animation running, and every dialog, menu and list
 * fully opaque, for several frames together. One look is not enough: it can fall between
 * a popover's mounting and its fade's first frame, and a contrast scan then measures
 * half-transparent text (WebKit, run 52809720162). A spinner repeats forever and is not waited for.
 */
export async function motionSettled(page: Page): Promise<void> {
  // Polled from here: waitForFunction takes an async function's promise itself for the answer.
  await expect
    .poll(
      () =>
        page.evaluate(async (frames) => {
          const still = () =>
            document.querySelector("h1, [data-page]") !== null &&
            document
              .getAnimations()
              .every(
                (animation) =>
                  animation.playState !== "running" ||
                  animation.effect?.getComputedTiming().iterations === Infinity,
              ) &&
            [
              ...document.querySelectorAll('[role="dialog"], [role="menu"], [role="listbox"]'),
            ].every((element) => getComputedStyle(element).opacity === "1");
          for (let frame = 0; frame < frames; frame += 1) {
            if (!still()) return false;
            await new Promise((next) => requestAnimationFrame(next));
          }
          return still();
        }, STILL_FRAMES),
      { timeout: 20_000 },
    )
    .toBe(true);
}

/** How long the browser's own idle signal is waited for, and how long the page must not change. */
const IDLE_MS = 15_000;
const UNCHANGED_MS = 500;

/**
 * Until the page has stopped loading and re-rendering. The browser's idle signal is asked for but
 * not relied on: in Chromium it once never came although every request on record had finished (run
 * 52816596390), so its absence is printed with the requests still open, and what decides is the
 * page itself: no change to its content for half a second.
 */
export async function pageSettled(page: Page): Promise<void> {
  const idle = await page
    .waitForLoadState("networkidle", { timeout: IDLE_MS })
    .then(() => true)
    .catch((error: unknown) => {
      if (error instanceof errors.TimeoutError) return false;
      throw error;
    });
  if (!idle) {
    const open = (await page.requests())
      .filter((request) => request.failure() === null && request.timing().responseEnd < 0)
      .map((request) => `${request.method()} ${new URL(request.url()).pathname}`);
    console.log(
      `no idle signal in ${IDLE_MS} ms; requests still open: ${open.join(", ") || "none"}`,
    );
  }
  await page.waitForFunction(
    (quiet) => {
      const seen = window as unknown as { __waslaChangedAt?: number };
      if (seen.__waslaChangedAt === undefined) {
        seen.__waslaChangedAt = performance.now();
        new MutationObserver(() => {
          seen.__waslaChangedAt = performance.now();
        }).observe(document, {
          subtree: true,
          childList: true,
          characterData: true,
          attributes: true,
        });
      }
      return performance.now() - seen.__waslaChangedAt >= quiet;
    },
    UNCHANGED_MS,
    { timeout: 20_000 },
  );
}
