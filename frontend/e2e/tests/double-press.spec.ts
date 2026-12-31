/**
 * One press sends one request, also when a hurried hand presses twice on a slow machine: both
 * presses are in before the page could draw the first. Each used to be sent, and each one counts
 * at the server: a second lead, a second note, a second invoice.
 */
import type { BrowserContext, Locator, Page } from "@playwright/test";

import { API_ORIGIN } from "../support/env";
import {
  label,
  logInThroughTheApp,
  useAddress,
  useLocale,
  verifiedOwner,
  WEB,
} from "../support/fe2";
import { ARRIVAL_BOUND_MS as BOUND } from "../support/fe4";
import { createLead, leadOf } from "../support/fe5";
import { expect, test } from "../support/page-guard";

test.use({ timezoneId: "Africa/Cairo" });
test.describe.configure({ timeout: 240_000 });

const C = "app.customers";

async function signIn(page: Page, context: BrowserContext, email: string): Promise<void> {
  await useAddress(context);
  await useLocale(context, "en");
  await logInThroughTheApp(page, "en", email);
  await page.waitForURL(`${WEB}/`);
  await expect(page.locator('[data-page="home"]')).toBeVisible({ timeout: BOUND });
}

/** Every POST the page has sent under `path`, by its path. */
function postsTo(page: Page, path: string): string[] {
  const posts: string[] = [];
  page.on("request", (request) => {
    if (request.method() !== "POST" || !request.url().startsWith(API_ORIGIN + path)) return;
    posts.push(new URL(request.url()).pathname);
  });
  return posts;
}

/** Two presses, the second made while the page is still busy with the first. */
async function pressTwice(page: Page, button: Locator): Promise<void> {
  await expect(button).toBeEnabled();
  await page.evaluate(() => {
    const busy = () => {
      const until = performance.now() + 300;
      while (performance.now() < until) continue;
    };
    window.addEventListener("click", busy, { capture: true, once: true });
  });
  // Playwright sends the presses of a double click without waiting for the page in between.
  await button.dblclick();
}

test("a lead, its note and its next status are each sent once", async ({ page, context }) => {
  const owner = await verifiedOwner("press");
  const { id } = await createLead(owner, { name: "Dina Test" });
  await signIn(page, context, owner.email);
  const posts = postsTo(page, "/api/v1/leads");

  await page.goto(`${WEB}/leads/${id}`);
  await expect(page.locator('[data-screen="lead"]')).toBeVisible({ timeout: BOUND });
  await page.locator("[data-note-composer] textarea").fill("Call after five.");
  await pressTwice(page, page.locator("[data-note-composer] button[type=submit]"));
  await expect(page.locator("[data-note]")).toHaveCount(1, { timeout: BOUND });
  expect(posts.splice(0)).toEqual([`/api/v1/leads/${id}/notes`]);

  // The menu is still on screen, closing, when the second press comes.
  await page.locator("[data-status-trigger]").first().click();
  await pressTwice(
    page,
    page.getByRole("menuitem", { name: label("en", `${C}.status.moveTo.contacted`) }),
  );
  await expect
    .poll(async () => (await leadOf(owner, id)).status, { timeout: BOUND })
    .toBe("contacted");
  await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0, { timeout: BOUND });
  expect(posts.splice(0)).toEqual([`/api/v1/leads/${id}/status`]);

  await page.goto(`${WEB}/leads`);
  await page.locator("[data-new-lead]").click();
  const form = page.locator("[data-lead-create]");
  await form.getByRole("textbox").first().fill("Nour Test");
  await pressTwice(page, form.getByRole("button", { name: label("en", `${C}.create.submit`) }));
  await expect(page.locator('[data-screen="lead"]')).toBeVisible({ timeout: BOUND });
  expect(posts).toEqual(["/api/v1/leads"]);
});

test("an upgrade opens one payment", async ({ page, context }) => {
  const owner = await verifiedOwner("press");
  await signIn(page, context, owner.email);
  const posts = postsTo(page, "/api/v1/billing/checkout");
  await page.goto(`${WEB}/billing`);
  await pressTwice(page, page.locator('[data-plan-price="pro:monthly"]'));
  await page.waitForURL(`${WEB}/billing/checkout/return**`, { timeout: BOUND });
  expect(posts).toHaveLength(1);
});
