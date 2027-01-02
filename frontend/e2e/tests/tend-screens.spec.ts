/**
 * What the redesigned screens promise and only a browser can show: a name longer than its line keeps
 * its first words in either direction, the Home chart is readable on a phone, a customer stays under
 * "Waiting on us" until someone answers (opening the conversation is not an answer), the bell says
 * that a channel stopped, and "(you)" follows the viewer's name in the page's direction.
 */
import type { BrowserContext, Page } from "@playwright/test";

import type { Locale } from "@wasla/i18n";

import { logInThroughTheApp, useAddress, useLocale, WEB } from "../support/fe2";
import { ARRIVAL_BOUND_MS, connectedOwner, freshCustomer, inbound, text } from "../support/fe4";
import { expect, test } from "../support/page-guard";
import { pageSettled } from "../support/settled";

test.describe.configure({ timeout: 300_000 });

const ARABIC = "محمد عبد الرحمن السيد أبو المعاطي صاحب شركة التشطيبات الحديثة والديكور";
const LATIN =
  "Abdelrahman Mohamed ElSayed Abdelrahman Mohamed ElSayed of the Cairo Finishing Company";

async function signIn(page: Page, context: BrowserContext, locale: Locale, email: string) {
  await useAddress(context);
  await useLocale(context, locale);
  await logInThroughTheApp(page, locale, email);
  await page.waitForURL(`${WEB}/`);
  await expect(page.locator('[data-page="home"]')).toBeVisible({ timeout: 30_000 });
}

/** Where a name's first letter is drawn: null when its line has room for all of it. */
const firstLetter = (page: Page, name: string) =>
  page.locator(".truncate", { hasText: name }).evaluateAll((lines) =>
    lines
      .filter((line) => line.getBoundingClientRect().width > 1)
      .map((line) => {
        const words = document.createTreeWalker(line, NodeFilter.SHOW_TEXT).nextNode()!;
        const letter = document.createRange();
        letter.setStart(words, 0);
        letter.setEnd(words, 1);
        const at = letter.getBoundingClientRect();
        const box = line.getBoundingClientRect();
        return at.left >= box.left - 2 && at.right <= box.right + 2;
      }),
  );

test("a name longer than its line keeps its first words, in either direction", async ({
  page,
  context,
}) => {
  const line = await connectedOwner("names");
  await inbound(line, freshCustomer(), text("السلام عليكم"), ARABIC);
  await inbound(line, freshCustomer(), text("Hello"), LATIN);
  await signIn(page, context, "en", line.owner.email);
  for (const path of ["/", "/inbox", "/contacts"]) {
    await page.goto(`${WEB}${path}`);
    for (const name of [ARABIC, LATIN]) {
      await expect(page.locator(".truncate", { hasText: name }).first()).toBeVisible();
      await pageSettled(page);
      const shown = await firstLetter(page, name);
      expect(shown.length, `${path} ${name}`).toBeGreaterThan(0);
      expect(shown, `${path} ${name}`).not.toContain(false);
    }
  }
});

for (const locale of ["en", "ar"] as const) {
  test(`the Home chart can be read on a phone, its days in the line's order (${locale})`, async ({
    page,
    context,
  }) => {
    const line = await connectedOwner("chart");
    await inbound(line, freshCustomer(), text("Hi"), "Mona");
    await signIn(page, context, locale, line.owner.email);
    const chart = page.locator("[data-line-series]");
    await expect(chart).toBeVisible({ timeout: 30_000 });
    const days = await chart.locator('[aria-hidden="true"] bdi').evaluateAll((all) =>
      all.map((day) => {
        const { left, right, height } = day.getBoundingClientRect();
        return { left, right, height };
      }),
    );
    expect(days.length).toBeGreaterThan(2);
    expect(Math.min(...days.map((day) => day.height))).toBeGreaterThan(9);
    // The oldest stands where the line begins, and none is written over the one before it.
    days.slice(1).forEach((day, index) => expect(day.left).toBeGreaterThan(days[index]!.right));
  });
}

test("the viewer's name comes before its \"(you)\", in the page's direction", async ({
  page,
  context,
}) => {
  const line = await connectedOwner("you");
  await signIn(page, context, "ar", line.owner.email);
  await page.goto(`${WEB}/settings/activity`);
  const you = page.locator("bdi", { hasText: "(أنت)" }).first();
  await expect(you).toBeVisible({ timeout: 30_000 });
  const [name, mark] = await you.evaluate((whole) => {
    const left = (node: Node) => {
      const range = document.createRange();
      range.selectNodeContents(node);
      return range.getBoundingClientRect().left;
    };
    return [left(whole.querySelector("bdi")!), left(whole.lastChild!)];
  });
  // Arabic reads from the right, whatever script the name is in.
  expect(mark).toBeLessThan(name);
});

test("a customer waits until someone answers, and the bell says a channel stopped", async ({
  page,
  context,
}) => {
  const line = await connectedOwner("waits");
  await inbound(line, freshCustomer(), text("Is it ready?"), "Mona");
  await signIn(page, context, "en", line.owner.email);
  await page.goto(`${WEB}/inbox?waiting=1`);
  const row = page.locator("[data-conversation-row]", { hasText: "Mona" });
  await expect(row).toBeVisible({ timeout: ARRIVAL_BOUND_MS });

  // Opened and read by a person: nobody has answered, so the customer still waits.
  const read = page.waitForResponse(
    (answer) => /\/conversations\/[^/]+\/read$/.test(answer.url()) && answer.ok(),
  );
  await row.click();
  await read;
  await page.goto(`${WEB}/inbox?waiting=1`);
  await expect(row).toBeVisible({ timeout: ARRIVAL_BOUND_MS });

  await row.click();
  await page.locator("[data-composer-field]").fill("Yes, it is.");
  const answered = page.waitForResponse(
    (answer) =>
      /\/conversations\/[^/]+\/messages$/.test(answer.url()) &&
      answer.request().method() === "POST" &&
      answer.ok(),
  );
  await page.locator("[data-send]").click();
  await answered;
  await page.goto(`${WEB}/inbox?waiting=1`);
  await pageSettled(page);
  await expect(row).toHaveCount(0, { timeout: ARRIVAL_BOUND_MS });

  // Meta refuses the number's token: the connection is still on, and its customers are not reached.
  await context.route("**/api/v1/channel-connections", async (route) => {
    const answer = await route.fetch();
    const connections = (await answer.json()) as Record<string, unknown>[];
    await route.fulfill({
      response: answer,
      json: connections.map((one) => ({ ...one, health: "auth_failed" })),
    });
  });
  await page.goto(`${WEB}/`);
  await expect(page.locator('[data-page="home"]')).toBeVisible();
  await page.locator("[data-notices-trigger]").click();
  await expect(page.locator('[data-alert="channel"]')).toBeVisible();
});
