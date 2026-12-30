import { expect, type Page } from "@playwright/test";

/** Frames in a row the page must hold still for. */
const STILL_FRAMES = 5;

/**
 * Until nothing is part-way through appearing: no finite animation running, and every dialog, menu
 * and list fully opaque, for several frames together. One look is not enough: it can fall between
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
