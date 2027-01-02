/** Every page says which page it is in the browser's tab, in words both catalogues have. */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { expect, it } from "vitest";

import { messagesFor } from "@wasla/i18n";

const pages = (folder: string): string[] =>
  readdirSync(folder, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? pages(join(folder, entry.name))
      : /^(page|not-found)\.tsx$/.test(entry.name)
        ? [join(folder, entry.name)]
        : [],
  );
const titleOf = (file: string) =>
  /export const generateMetadata = titled\("([\w.]+)"\);/.exec(readFileSync(file, "utf8"))?.[1];
const say = (locale: "en" | "ar", key: string): unknown =>
  key
    .split(".")
    .reduce<unknown>((node, part) => (node as Record<string, unknown>)[part], messagesFor(locale));

it("names every page in its tab", () => {
  // The pages of the test builds are no product pages.
  const files = pages("app").filter((file) => !file.includes("test-only"));
  expect(files.length).toBeGreaterThan(30);
  expect(files.filter((file) => !titleOf(file))).toEqual([]);
  for (const key of files.map((file) => titleOf(file)!)) {
    for (const locale of ["en", "ar"] as const) {
      expect(say(locale, key), `${locale}:${key}`).toEqual(expect.stringMatching(/^[^{<]+$/));
    }
  }
});
