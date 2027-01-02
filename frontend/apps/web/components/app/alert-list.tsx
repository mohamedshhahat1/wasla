"use client";

import { useQuery } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import NextLink from "next/link";
import { useTranslations } from "next-intl";
import type { ReactNode } from "react";

import { queryKey, unwrap } from "@wasla/api-client";
import { Icon } from "@wasla/ui";

import type { Alert } from "../../lib/alerts";
import { canManageChannels } from "../../lib/channels";
import { useSession } from "../session-provider";
import { useWorkspace } from "./workspace-context";

function useAlertWords(): (alert: Alert) => { title: string; detail: ReactNode } {
  const t = useTranslations("app");
  const { session } = useSession();
  const { scope, role } = useWorkspace();
  const accounts = useQuery({
    queryKey: queryKey(scope, "whatsapp-accounts"),
    queryFn: () => unwrap(session.api.GET("/api/v1/whatsapp/accounts")),
    staleTime: 5 * 60_000,
  });
  return (alert) => {
    switch (alert.kind) {
      case "channel": {
        const number = accounts.data?.accounts.find(
          (account) => account.id === alert.connectionId,
        )?.display_phone_number;
        return {
          title: t(`channels.health.${alert.health}`),
          detail: number ? <bdi dir="ltr">{number}</bdi> : null,
        };
      }
      case "gate":
        return {
          title:
            alert.key === "payment"
              ? t("gates.payment.owner")
              : alert.key === "billing-member"
                ? t("gates.payment.member")
                : alert.key === "ended"
                  ? t("gates.ended.title")
                  : alert.key === "capacity-over"
                    ? t("gates.capacity.over")
                    : t("gates.capacity.reduction"),
          detail: null,
        };
      case "allowance":
        return {
          title: canManageChannels(role) ? t("gates.allowance.title") : t("gates.allowance.member"),
          detail: null,
        };
      case "no-agent":
        return {
          title: t("homeWarnings.noAgentTitle"),
          detail: alert.href ? null : t("homeWarnings.noAgentMember"),
        };
    }
  };
}

/** The bell's first part: what has stopped working, each leading to where it is put right. */
export function AlertList({
  alerts,
  onFollow,
}: {
  alerts: readonly Alert[];
  onFollow: () => void;
}) {
  const t = useTranslations("app.frame");
  const words = useAlertWords();
  return (
    <ul aria-label={t("needsAttention")} className="m-0 flex list-none flex-col gap-1 p-0">
      {alerts.map((alert) => {
        const { title, detail } = words(alert);
        const content = (
          <>
            <span
              aria-hidden="true"
              className="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-danger-subtle text-danger"
            >
              <Icon icon={TriangleAlert} name="TriangleAlert" size={16} />
            </span>
            <span className="flex min-w-0 flex-1 flex-col gap-1">
              <span className="text-md font-bold">{title}</span>
              {detail ? <span className="text-sm text-text-muted">{detail}</span> : null}
            </span>
          </>
        );
        const className = "flex items-center gap-3 rounded-lg px-3 py-3 text-text";
        return (
          <li key={alert.key} data-alert={alert.key.split(":")[0]}>
            {alert.href ? (
              <NextLink
                href={alert.href}
                onClick={onFollow}
                className={`${className} no-underline hover:bg-surface-sunken focus-visible:outline-2 focus-visible:outline-focus`}
              >
                {content}
              </NextLink>
            ) : (
              <span className={className}>{content}</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}
