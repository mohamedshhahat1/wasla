"use client";

import NextLink from "next/link";
import { usePathname } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { Suspense, useEffect, useState, type ReactNode } from "react";

import {
  AppShell,
  Link,
  LiveIndicator,
  NavDock,
  NavList,
  NavMore,
  ThemeToggle,
  Wordmark,
  type LiveState,
  type NavItem,
  type NavLinkRender,
} from "@wasla/ui";

import { publicEnv } from "../../lib/env";
import { capCount } from "../../lib/inbox/live";
import { currentEntry, entriesFor } from "../../lib/navigation";
import type { SharedState } from "../../lib/stream-coordinator";
import { appNow } from "../../lib/test-hooks";
import { useTheme } from "../../lib/use-theme";
import { LocaleReconciler } from "../account/locale-reconciler";
import { ApiHealth } from "../api-health";
import { PageGate } from "../page-gate";
import { useSession } from "../session-provider";
import { AccountMenu } from "./account-menu";
import { ConnectionCard } from "./connection-card";
import { GateBanners, GateFullState } from "./gate-views";
import { NewMenu } from "./new-menu";
import { Notices } from "./notices";
import { GlobalSearch } from "./search";
import { useUnreadSummary } from "./waiting";
import { WorkspaceProvider, useWorkspace } from "./workspace-context";
import { WorkspaceSwitcher } from "./workspace-switcher";

function liveOf(state: SharedState): LiveState {
  switch (state.kind) {
    case "open":
      return "live";
    case "connecting":
      return "connecting";
    case "waiting":
      return "paused";
    case "ended":
      return "down";
    case "stopped":
      return "off";
  }
}

/** The first places on the phone's bar; the others are behind "More". */
const DOCK_PLACES = 4;

const renderNavLink: NavLinkRender = ({ href, children, ...rest }) => (
  <NextLink href={href} {...rest}>
    {children}
  </NextLink>
);

/** The time of day on the top bar, set after mount and moved on each minute. */
function useClock(locale: string): string | null {
  const [time, setTime] = useState<string | null>(null);
  useEffect(() => {
    const format = new Intl.DateTimeFormat(`${locale}-u-nu-latn`, { timeStyle: "short" });
    const tick = () => setTime(format.format(new Date(appNow())));
    tick();
    const timer = setInterval(tick, 10_000);
    return () => clearInterval(timer);
  }, [locale]);
  return time;
}

function Frame({ children }: { children: ReactNode }) {
  const t = useTranslations("app");
  const auth = useTranslations("auth");
  const common = useTranslations("common");
  const shell = useTranslations("shell");
  const locale = useLocale();
  const pathname = usePathname();
  const { role, workspaceName, decision, liveState } = useWorkspace();
  // UR-10 / IL-07: the team's unread customer messages beside Inbox, on every page of the shell;
  // refetched on the frames that change it (RT-01), never while a full gate state holds.
  const summary = useUnreadSummary();
  const unreadMessages = summary.data?.unread_messages ?? 0;
  const current = currentEntry(pathname);
  const live = liveOf(liveState);
  const liveLabel =
    live === "live"
      ? t("live.live")
      : live === "connecting"
        ? t("live.connecting")
        : live === "paused"
          ? t("live.paused")
          : t("live.down");
  const roleLabel = role ? auth(`roles.${role}`) : "";
  const { dark, choose } = useTheme();
  const time = useClock(locale);
  const items: NavItem[] = entriesFor(role).map((entry) => ({
    key: entry.key,
    href: entry.route,
    label: t(`nav.${entry.labelKey}` as "nav.home"),
    ...(t.has(`navShort.${entry.labelKey}` as "navShort.inbox")
      ? { shortLabel: t(`navShort.${entry.labelKey}` as "navShort.inbox") }
      : {}),
    icon: entry.icon,
    iconName: entry.iconName,
    current: entry.key === current,
    ...(entry.key === "inbox" && unreadMessages > 0
      ? {
          count: capCount(unreadMessages, 999),
          countLabel: t("inboxUnread", { count: unreadMessages }),
        }
      : {}),
  }));
  return (
    <AppShell
      skipLabel={common("skipToContent")}
      brand={
        <Wordmark
          name={common("appName")}
          detail={<WorkspaceSwitcher variant="line" />}
          tone="inverse"
        />
      }
      phoneBrand={<Wordmark name={common("appName")} />}
      navSection={t("navSection")}
      search={<GlobalSearch />}
      sidebarFooter={
        <>
          <ConnectionCard />
          <AccountMenu workspaceName={workspaceName} roleLabel={roleLabel} />
        </>
      }
      barEnd={
        <>
          {live === "off" ? null : (
            <span className={live === "live" ? "max-md:hidden" : undefined}>
              <LiveIndicator state={live} label={liveLabel} time={time} />
            </span>
          )}
          <ThemeToggle
            dark={dark}
            label={t("theme.dark")}
            onToggle={() => choose(dark ? "light" : "dark")}
          />
          {decision.fullState ? null : (
            <>
              <Notices unread={unreadMessages} />
              <NewMenu />
            </>
          )}
        </>
      }
      navLabel={t("navLabel")}
      navigation={<NavList items={items} renderLink={renderNavLink} />}
      dock={<NavDock items={items.slice(0, DOCK_PLACES)} renderLink={renderNavLink} />}
      menuLabel={t("frame.more")}
      more={
        <>
          <NavMore items={items.slice(DOCK_PLACES)} renderLink={renderNavLink} />
          <div className="flex flex-col gap-3 border-t border-border pt-3">
            <WorkspaceSwitcher />
            <AccountMenu workspaceName={workspaceName} roleLabel={roleLabel} surface="panel" />
          </div>
        </>
      }
      banners={decision.fullState ? null : <GateBanners />}
      footer={
        <footer>
          <div className="flex flex-wrap items-center justify-between gap-3 px-gutter pb-6 text-sm">
            <Link href={`${publicEnv().marketingOrigin}/${locale}/`}>{shell("aboutWasla")}</Link>
            <ApiHealth />
          </div>
        </footer>
      }
    >
      <LocaleReconciler />
      {decision.fullState ? <GateFullState state={decision.fullState} /> : children}
    </AppShell>
  );
}

/** Keyed by workspace and session generation: a switch or a sign-in starts every gate afresh. */
function KeyedFrame({ children }: { children: ReactNode }) {
  const { workspace, generation } = useSession();
  return (
    <WorkspaceProvider key={`${workspace?.id ?? "none"}:${generation}`}>
      <Frame>{children}</Frame>
    </WorkspaceProvider>
  );
}

/**
 * The signed-in shell (APP-SHELL, SH-01): FE-2's routing decides first (signed out → /login,
 * unverified → /verify, no workspace → /workspaces/new); then the frame, the gates and the page.
 */
export function AppFrame({ children }: { children: ReactNode }) {
  return (
    <Suspense>
      <PageGate need="workspace">
        <KeyedFrame>{children}</KeyedFrame>
      </PageGate>
    </Suspense>
  );
}
