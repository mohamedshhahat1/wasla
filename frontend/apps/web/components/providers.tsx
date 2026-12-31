"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { useEffect, useState, type ReactNode } from "react";

import type { Direction, Locale } from "@wasla/i18n";
import { applyThemeChoice } from "@wasla/session";
import { ToastViewport, UiProvider } from "@wasla/ui";

import { SessionProvider } from "./session-provider";

/** TanStack Query, the design system's root with the server's dir, and the session (FE-2). */
export function Providers({
  locale,
  dir,
  children,
}: {
  locale: Locale;
  dir: Direction;
  children: ReactNode;
}) {
  const t = useTranslations("common");
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
      }),
  );
  // ADR-206: a stored light / dark choice goes on <html data-theme> once the page runs; without
  // one the theme follows the system (tokens.css).
  useEffect(() => {
    applyThemeChoice();
  }, []);
  return (
    <QueryClientProvider client={client}>
      <UiProvider dir={dir} locale={locale}>
        <SessionProvider>{children}</SessionProvider>
        <ToastViewport label={t("notifications")} />
      </UiProvider>
    </QueryClientProvider>
  );
}
