"use client";

import NextLink from "next/link";
import { useTranslations } from "next-intl";

import { Avatar, Badge, CountBadge } from "@wasla/ui";

import { capCount } from "../../lib/inbox/live";
import { DEFAULT_VIEW, inboxHref } from "../../lib/inbox/view";
import { useTimes } from "../customers/shared";
import { whoOf, type ConversationRead } from "../inbox/people";

/** Conversations waiting for an answer, a line each: the bell, home and the inbox share it. */
export function WaitingList({
  rows,
  onFollow,
  compact = false,
}: {
  rows: readonly ConversationRead[];
  onFollow?: () => void;
  /** Without the last message's words. */
  compact?: boolean;
}) {
  const t = useTranslations("app.inbox");
  const times = useTimes();
  return (
    <ul className="m-0 flex list-none flex-col gap-1 p-0" data-waiting-list="">
      {rows.map((row) => {
        const who = whoOf(row) ?? t("unknownCustomer");
        const count = row.unread_count ?? 0;
        const time = times(row.last_message_at);
        const urgent = row.priority !== "normal";
        return (
          <li key={row.id}>
            <NextLink
              href={inboxHref(DEFAULT_VIEW, row.id)}
              onClick={() => onFollow?.()}
              className={`flex items-start gap-3 rounded-lg px-3 py-3 text-text no-underline focus-visible:outline-2 focus-visible:outline-focus ${
                urgent ? "bg-danger-subtle" : "hover:bg-surface-sunken"
              }`}
            >
              <Avatar name={who} size={compact ? "sm" : "md"} />
              <span className="flex min-w-0 flex-1 flex-col gap-1">
                <span className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-md font-bold">
                    <bdi>{who}</bdi>
                  </span>
                  <span className="shrink-0 text-xs font-strong text-primary">{time?.time}</span>
                </span>
                <span className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-sm text-text">
                    {row.last_message?.excerpt ? (
                      <bdi dir="auto">{row.last_message.excerpt}</bdi>
                    ) : null}
                  </span>
                  {count > 0 ? (
                    <CountBadge value={capCount(count, 99)} label={t("unreadCount", { count })} />
                  ) : null}
                </span>
                {urgent ? (
                  <span>
                    <Badge tone="danger">{t(`priority.${row.priority}` as "priority.high")}</Badge>
                  </span>
                ) : null}
              </span>
            </NextLink>
          </li>
        );
      })}
    </ul>
  );
}
