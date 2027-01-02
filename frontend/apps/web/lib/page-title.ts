import type { Metadata } from "next";
import { getTranslations } from "next-intl/server";

/**
 * A page's `generateMetadata`: the page's own name before the product's, so tabs, the history and a
 * screen reader's announcement of a new page tell the pages apart (WCAG 2.4.2). Always the kind of
 * page and never whose: a customer's name would stay in the browser's history.
 */
export const titled = (key: string) => async (): Promise<Metadata> => ({
  title: (await getTranslations())(key),
});
