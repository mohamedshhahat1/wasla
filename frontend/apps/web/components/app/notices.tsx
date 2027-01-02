"use client";

import { Bell } from "lucide-react";
import NextLink from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { dirOf, isLocale } from "@wasla/i18n";
import { buttonClasses, IconButton, Popover } from "@wasla/ui";

import { inboxHref, DEFAULT_VIEW } from "../../lib/inbox/view";
import { nothingToShow } from "../../lib/read-failed";
import { AlertList } from "./alert-list";
import { useAlerts } from "./alerts";
import { useUnreadConversations } from "./waiting";
import { WaitingList } from "./waiting-list";

/**
 * The bell: what has stopped working (a channel, the AI's answers, the plan), then the
 * conversations with messages nobody has read, the newest first.
 */
export function Notices({ unread }: { unread: number }) {
  const t = useTranslations("app.frame");
  const inbox = useTranslations("app.inbox");
  const requested = useLocale();
  const dir = dirOf(isLocale(requested) ? requested : "en");
  const [open, setOpen] = useState(false);
  const alerts = useAlerts();
  const waiting = useUnreadConversations(open);
  const rows = waiting.data?.items ?? [];
  const says = [
    alerts.length > 0 ? t("alertCount", { count: alerts.length }) : null,
    unread > 0 ? inbox("unreadCount", { count: unread }) : null,
  ].filter((part) => part !== null);
  const close = () => setOpen(false);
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
            label={says.length ? `${t("notices")}: ${says.join(" · ")}` : t("notices")}
            data-notices-trigger=""
          />
        }
      >
        <div className="flex items-center justify-between gap-3 px-3 pt-2 pb-3">
          <p className="m-0 text-lg font-bold text-text">{t("notices")}</p>
          <NextLink
            href={inboxHref({ ...DEFAULT_VIEW, unread: true })}
            onClick={close}
            className={buttonClasses("secondary", undefined, "sm")}
          >
            {t("openInbox")}
          </NextLink>
        </div>
        {alerts.length > 0 ? (
          <>
            <AlertList alerts={alerts} onFollow={close} />
            <p className="wasla-label m-0 px-3 pt-3 pb-2 text-text-muted">{t("unreadTitle")}</p>
          </>
        ) : null}
        {waiting.isPending || nothingToShow(waiting) || rows.length === 0 ? (
          <p role="status" className="m-0 px-3 pb-5 text-md text-text-muted">
            {waiting.isPending
              ? t("loading")
              : nothingToShow(waiting)
                ? t("loadError")
                : t("nothingWaiting")}
          </p>
        ) : (
          <WaitingList rows={rows} compact onFollow={close} />
        )}
      </Popover>
      {unread > 0 || alerts.length > 0 ? (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute end-3 top-3 size-3 rounded-full border-2 border-surface bg-danger"
        />
      ) : null}
    </span>
  );
}
