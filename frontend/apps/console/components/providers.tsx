"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";

import type { Direction, Locale } from "@wasla/i18n";
import { applyThemeChoice } from "@wasla/session";
import { UiProvider } from "@wasla/ui";

/** TanStack Query with the console's rules (no queries in FE-1) and the design system root. */
export function Providers({
  locale,
  dir,
  children,
}: {
  locale: Locale;
  dir: Direction;
  children: ReactNode;
}) {
  const [client] = useState(
    () =>
      new QueryClient({
        // Every staff read is audited (plan section 15): no refetch nobody asked for.
        defaultOptions: {
          queries: {
            retry: false,
            staleTime: Infinity,
            refetchOnWindowFocus: false,
            refetchOnReconnect: false,
          },
        },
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
        {children}
      </UiProvider>
    </QueryClientProvider>
  );
}
