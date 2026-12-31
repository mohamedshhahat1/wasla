import { getLocale, getTranslations } from "next-intl/server";
import type { ReactNode } from "react";

import { isLocale } from "@wasla/i18n";
import { Button, Link, Wordmark } from "@wasla/ui";

import { publicEnv } from "../lib/env";
import { ApiHealth } from "./api-health";
import { LanguageSwitcher } from "./language-switcher";

/** The console's signed-out shell: its own name and accent, language, a sign-in not there yet. */
export async function Shell({ children }: { children: ReactNode }) {
  const t = await getTranslations("shell");
  const common = await getTranslations("common");
  const requested = await getLocale();
  const locale = isLocale(requested) ? requested : "en";
  const env = publicEnv();
  return (
    <div className="flex min-h-dvh flex-col">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:m-3 focus:rounded-full focus:bg-surface-raised focus:px-5 focus:py-3 focus:font-semibold focus:text-primary focus:shadow-lg"
      >
        {common("skipToContent")}
      </a>
      <header>
        <div className="mx-auto flex w-full max-w-page flex-wrap items-center justify-between gap-4 px-gutter py-4">
          <p className="m-0">
            <Wordmark name={t("consoleName")} detail={t("consoleTagline")} />
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <LanguageSwitcher current={locale} label={common("languageLabel")} />
            <Button disabled aria-describedby="sign-in-soon">
              {t("signIn")}
            </Button>
            <span id="sign-in-soon" className="text-sm text-text-muted">
              {t("comingSoon")}
            </span>
          </div>
        </div>
      </header>
      <main id="main" className="mx-auto w-full max-w-page flex-1 px-gutter py-6 sm:py-10">
        {children}
      </main>
      <footer>
        <div className="mx-auto flex w-full max-w-page flex-wrap items-center justify-between gap-3 px-gutter pb-6 text-sm">
          <Link href={`${env.marketingOrigin}/${locale}/`}>{t("aboutWasla")}</Link>
          <ApiHealth />
        </div>
      </footer>
    </div>
  );
}
