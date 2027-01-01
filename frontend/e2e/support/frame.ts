/**
 * The frame's places by width (ADR-206, item 8): from 768 px everything sits in the sidebar; on a
 * phone the bottom bar holds the first four entries and "More" the rest, the switcher and the account.
 */
import { expect, type Locator, type Page } from "@playwright/test";

export const onPhone = (page: Page) => (page.viewportSize()?.width ?? 1280) < 768;

/** Opens the phone's "More" panel when it is closed; nothing to do on a wider screen. */
export async function openMore(page: Page): Promise<void> {
  if (!onPhone(page)) return;
  // A link pressed in it a moment ago closed it, and it stays on the page while it fades: that one
  // is neither open nor gone.
  await expect(page.locator('[data-nav-sheet][data-state="closed"]')).toHaveCount(0);
  const panel = page.locator('[data-nav-sheet][data-state="open"]');
  if ((await panel.count()) === 0) await page.locator("[data-nav-trigger]").click();
  await expect(panel).toBeVisible();
}

export async function openAccount(page: Page): Promise<void> {
  await openMore(page);
  await page.locator("[data-account-trigger]").filter({ visible: true }).click();
}

export async function openSwitcher(page: Page): Promise<void> {
  await openMore(page);
  await page.locator("[data-switcher-trigger]").filter({ visible: true }).click();
}

/** The navigation's links on the screen: the sidebar's, or the bar's and the open panel's. */
export function navLinks(page: Page): Locator {
  return page
    .locator("[data-nav-list], [data-nav-dock], [data-nav-more]")
    .getByRole("link")
    .filter({ visible: true });
}

export function navLink(page: Page, name: string): Locator {
  return page
    .locator("[data-nav-list], [data-nav-dock], [data-nav-more]")
    .getByRole("link", { name, exact: true })
    .filter({ visible: true });
}

/**
 * The page itself is there (see settled.ts) and no finite animation is running: the page's blocks and a popover fade in, and a contrast scan
 * mid-fade measures half-transparent text. A spinner repeats for ever and is not waited for.
 */
export async function still(page: Page): Promise<void> {
  await page.waitForFunction(
    () =>
      document.querySelector("h1, [data-page]") !== null &&
      document
        .getAnimations()
        .every(
          (animation) =>
            animation.playState !== "running" ||
            animation.effect?.getComputedTiming().iterations === Infinity,
        ),
  );
}
