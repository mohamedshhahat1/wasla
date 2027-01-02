"use client";

import { useLocale } from "next-intl";
import { useCallback } from "react";

/**
 * A date, or a date and time, in the page's language and the viewer's own time zone, as the inbox
 * says them. Not next-intl's formatter: with no zone given it uses the server's.
 */
export function useWhen(): (iso: string, style: Intl.DateTimeFormatOptions) => string {
  const locale = useLocale();
  return useCallback(
    (iso, style) => new Intl.DateTimeFormat(`${locale}-u-nu-latn`, style).format(new Date(iso)),
    [locale],
  );
}
