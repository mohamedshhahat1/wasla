"use client";

import { useQuery } from "@tanstack/react-query";
import { MessageCircle, TriangleAlert, Unplug } from "lucide-react";
import NextLink from "next/link";
import { useTranslations } from "next-intl";

import { queryKey, unwrap } from "@wasla/api-client";
import { SidebarCard, type NavLinkRender } from "@wasla/ui";

import { brokenHealth } from "../../lib/alerts";
import { useSession } from "../session-provider";
import { useWorkspace } from "./workspace-context";

const renderLink: NavLinkRender = ({ href, children, ...rest }) => (
  <NextLink href={href} {...rest}>
    {children}
  </NextLink>
);

/**
 * The sidebar's connection card: the connected WhatsApp number, that one has stopped working, or
 * that none is connected yet.
 * The same two reads the inbox and the channels page make, under the same keys.
 */
export function ConnectionCard() {
  const t = useTranslations("app.frame");
  const { session } = useSession();
  const { scope, decision } = useWorkspace();
  const enabled = Boolean(scope.workspaceId) && !decision.fullState;
  const connections = useQuery({
    queryKey: queryKey(scope, "channel-connections"),
    queryFn: () => unwrap(session.api.GET("/api/v1/channel-connections")),
    staleTime: 5 * 60_000,
    enabled,
  });
  const accounts = useQuery({
    queryKey: queryKey(scope, "whatsapp-accounts"),
    queryFn: () => unwrap(session.api.GET("/api/v1/whatsapp/accounts")),
    staleTime: 5 * 60_000,
    enabled,
  });
  if (!connections.data) return null;
  const active = connections.data.filter((row) => row.status === "active");
  const number = active
    .map((row) => accounts.data?.accounts.find((account) => account.id === row.id))
    .find((account) => account?.display_phone_number)?.display_phone_number;
  const connected = active.length > 0;
  // "Connected" in green while Meta refuses the number would send its owner looking elsewhere.
  const broken = connections.data.find((row) => brokenHealth(row) !== null);
  if (broken) {
    return (
      <SidebarCard
        icon={TriangleAlert}
        iconName="TriangleAlert"
        title={t("channelBroken")}
        detail={t("channelBrokenHint")}
        href={`/channels/${broken.id}`}
        renderLink={renderLink}
      />
    );
  }
  return (
    <SidebarCard
      icon={connected ? MessageCircle : Unplug}
      iconName={connected ? "MessageCircle" : "Unplug"}
      tone={connected ? "ok" : "neutral"}
      title={connected ? t("connected") : t("notConnected")}
      detail={
        connected ? (
          active.length > 1 ? (
            t("numbers", { count: active.length })
          ) : number ? (
            <bdi dir="ltr">{number}</bdi>
          ) : null
        ) : (
          t("connectHint")
        )
      }
      href="/channels"
      renderLink={renderLink}
    />
  );
}
