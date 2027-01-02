"use client";

import { Bell } from "lucide-react";
import NextLink from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { dirOf, isLocale } from "@wasla/i18n";
import { buttonClasses, IconButton, Popover } from "@wasla/ui";

import { inboxHref, DEFAULT_VIEW } from "../../lib/inbox/view";
import { nothingToShow } from "../../lib/read-failed";
import { useWaiting } from "./waiting";
import { WaitingList } from "./waiting-list";

/** The bell: the conversations with messages nobody has read, the newest first. */
export function Notices({ unread }: { unread: number }) {
  const t = useTranslations("app.frame");
  const inbox = useTranslations("app.inbox");
  const requested = useLocale();
  const dir = dirOf(isLocale(requested) ? requested : "en");
  const [open, setOpen] = useState(false);
  const waiting = useWaiting(open);
  const rows = waiting.data?.items ?? [];
  return (
    <span className="relative inline-flex">
      <Popover
        dir={dir}
        align="end"
        panel="notices"
        label={t("notices")}
        open={open}
        onOpenChange={setOpen}
        trigger={
          <IconButton
            icon={Bell}
            iconName="Bell"
            tone="raised"
            label={
              unread > 0
                ? `${t("notices")}: ${inbox("unreadCount", { count: unread })}`
                : t("notices")
            }
            data-notices-trigger=""
          />
        }
      >
        <div className="flex items-center justify-between gap-3 px-3 pt-2 pb-3">
          <p className="m-0 text-lg font-bold text-text">{t("notices")}</p>
          <NextLink
            href={inboxHref({ ...DEFAULT_VIEW, unread: true })}
            onClick={() => setOpen(false)}
            className={buttonClasses("secondary", undefined, "sm")}
          >
            {t("openInbox")}
          </NextLink>
        </div>
        {waiting.isPending || nothingToShow(waiting) || rows.length === 0 ? (
          <p role="status" className="m-0 px-3 pb-5 text-md text-text-muted">
            {waiting.isPending
              ? t("loading")
              : nothingToShow(waiting)
                ? t("loadError")
                : t("nothingWaiting")}
          </p>
        ) : (
          <WaitingList rows={rows} compact onFollow={() => setOpen(false)} />
        )}
      </Popover>
      {unread > 0 ? (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute end-3 top-3 size-3 rounded-full border-2 border-surface bg-danger"
        />
      ) : null}
    </span>
  );
}
