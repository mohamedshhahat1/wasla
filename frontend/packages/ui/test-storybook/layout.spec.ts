/**
 * CM-03 / RS-03 (FE-RD): AuthLayout puts the brand panel at the inline end - on the right in
 * English, on the left in Arabic - beside the form on a wide screen. Chromium, 1280.
 */
import { expect, test } from "@playwright/test";

import { DIRECTIONS, openStory } from "./story";

for (const { locale, dir } of DIRECTIONS) {
  const side = dir === "rtl" ? "left" : "right";
  test(`AuthLayout ${dir}: the brand panel is at the inline end (the ${side})`, async ({
    page,
  }) => {
    await openStory(page, "composites-layout--auth-screen", locale);
    const form = await page.getByRole("heading", { level: 1 }).boundingBox();
    const panel = await page.locator("[data-brand-panel]").boundingBox();
    if (!form || !panel) throw new Error("no box");
    if (dir === "rtl") expect(panel.x + panel.width).toBeLessThanOrEqual(form.x);
    else expect(panel.x).toBeGreaterThanOrEqual(form.x + form.width);
  });
}

// At 1280 the Arabic "set up the AI agent" button stuck out of its step, over the next one.
for (const { locale, dir } of DIRECTIONS) {
  test(`Checklist ${dir}: a step's button stays inside its step`, async ({ page }) => {
    await openStory(page, "composites-app--checklist-columns", locale);
    const steps = await page.locator("[data-step]").all();
    expect(steps).toHaveLength(5);
    for (const step of steps) {
      const box = await step.boundingBox();
      const button = await step.getByRole("button").boundingBox();
      if (!box || !button) throw new Error("no box");
      expect(button.x).toBeGreaterThanOrEqual(box.x);
      expect(button.x + button.width).toBeLessThanOrEqual(box.x + box.width);
      expect(button.y + button.height).toBeLessThanOrEqual(box.y + box.height);
    }
  });
}
