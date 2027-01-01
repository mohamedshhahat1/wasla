"use client";

import { useQuery } from "@tanstack/react-query";
import { Inbox, Mail, RadioTower, Target, UserRound } from "lucide-react";
import NextLink from "next/link";
import { useFormatter, useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { queryKey, unwrap } from "@wasla/api-client";
import { Banner, Button, buttonClasses, Icon, PageHeader, StatCard } from "@wasla/ui";

import { answeringAgent, noAnsweringAgent } from "../../lib/ai/agent-status";
import { canManageChannels } from "../../lib/channels";
import { allowanceExhausted } from "../../lib/gates";
import { agentHref } from "../../lib/knowledge/view";
import { HOME_CONVERSATIONS } from "../../lib/stream-handlers";
import { useAgents } from "../ai/agents-list";
import { LeadCreateDialog } from "../customers/lead-create-dialog";
import { useMinuteClock } from "../customers/shared";
import { useSession } from "../session-provider";
import { CardBody } from "./card-body";
import { CoexistenceWarnings } from "./coexistence-warnings";
import {
  ActivityPanel,
  AgentsPanel,
  LeadBoard,
  MessagesPanel,
  OwnerlessPanel,
  UsagePanel,
  WaitingPanel,
} from "./home-panels";
import { OnboardingChecklist } from "./onboarding-checklist";
import { useUnreadSummary } from "./waiting";
import { useWorkspace } from "./workspace-context";

/** The page size home reads: one page, never a count endpoint (HM-01). */
export const HOME_PAGE_SIZE = 20;

/**
 * HM6-01 / HM6-02: until an ACTIVE default agent exists, every member is told nobody answers
 * customers (owners and administrators get the way to fix it); and owners and administrators are
 * told when ready documents are out of every answering agent's reach. Read from the agents list
 * the checklist already reads - no new request.
 */
function AnswerWarnings({ manager }: { manager: boolean }) {
  const t = useTranslations("app.homeWarnings");
  const agents = useAgents();
  if (!agents.data) return null;
  const missing = noAnsweringAgent(agents.data);
  const unreachable = manager && agents.data.some((agent) => agent.knowledge_unreachable);
  const answering = answeringAgent(agents.data);
  if (!missing && !unreachable) return null;
  return (
    <div className="flex flex-col gap-3" data-home-warnings="">
      {missing ? (
        <Banner
          tone="warning"
          name="no-answering-agent"
          title={t("noAgentTitle")}
          action={
            manager ? (
              <NextLink
                href={
                  missing.kind === "defaultInactive" ? agentHref(missing.agentId) : "/ai/agents"
                }
                className={buttonClasses("secondary")}
              >
                {missing.kind === "defaultInactive"
                  ? t("defaultInactiveAction")
                  : t("noAgentAction")}
              </NextLink>
            ) : undefined
          }
        >
          {/* The title says it; the owner's way to fix it is the action, so only a turned-off
              default and a member's case need a sentence. */}
          {manager
            ? missing.kind === "defaultInactive"
              ? t("defaultInactiveAdmin")
              : null
            : t("noAgentMember")}
        </Banner>
      ) : null}
      {unreachable ? (
        <Banner
          tone="warning"
          name="knowledge-unreachable"
          title={t("unreachableTitle")}
          action={
            <NextLink
              href={answering ? agentHref(answering.id) : "/ai/agents"}
              className={buttonClasses("secondary")}
            >
              {t("unreachableAction")}
            </NextLink>
          }
        />
      ) : null}
    </div>
  );
}

/** The time of day the greeting speaks of, in the viewer's own time zone. */
function greetingAt(now: Date): "morning" | "afternoon" | "evening" {
  const hour = now.getHours();
  return hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening";
}

/** APP-HOME (HM-01, HM-02), laid out as the template's "Today" (ADR-206). */
export function Home() {
  const t = useTranslations("app");
  const auth = useTranslations("auth");
  const locale = useLocale();
  const format = useFormatter();
  const { session, profile } = useSession();
  const { scope, role, workspaceName, allowance } = useWorkspace();
  const manager = canManageChannels(role);
  const [creating, setCreating] = useState(false);
  const now = new Date(useMinuteClock());

  const conversations = useQuery({
    queryKey: queryKey(scope, HOME_CONVERSATIONS),
    queryFn: () =>
      unwrap(
        session.api.GET("/api/v1/conversations", { params: { query: { limit: HOME_PAGE_SIZE } } }),
      ),
  });
  const connections = useQuery({
    queryKey: queryKey(scope, "channel-connections"),
    queryFn: () => unwrap(session.api.GET("/api/v1/channel-connections")),
  });
  const mine = useQuery({
    queryKey: [...queryKey(scope, HOME_CONVERSATIONS), "mine"],
    queryFn: () =>
      unwrap(
        session.api.GET("/api/v1/conversations", {
          params: { query: { assigned_to: "me", limit: HOME_PAGE_SIZE } },
        }),
      ),
    enabled: !manager,
  });
  const leads = useQuery({
    queryKey: queryKey(scope, "lead-statistics"),
    queryFn: () => unwrap(session.api.GET("/api/v1/leads/statistics")),
    enabled: manager,
  });
  const unread = useUnreadSummary();

  const number = (value: number) => format.number(value, { numberingSystem: "latn" });
  const pageCount = (page: { items: unknown[]; next_cursor?: string | null }) =>
    page.next_cursor
      ? t("home.conversationsMore", { count: number(page.items.length) })
      : number(page.items.length);
  const firstName = (profile?.full_name ?? "").trim().split(/\s+/)[0] || profile?.email || "";
  const today = new Intl.DateTimeFormat(`${locale}-u-nu-latn`, {
    weekday: "long",
    day: "numeric",
    month: "long",
  }).format(now);

  return (
    <div className="flex flex-col gap-5" data-testid="signed-in" data-page="home">
      <PageHeader
        eyebrow={
          <>
            {today} · <bdi data-testid="active-workspace">{workspaceName}</bdi>
            {/* Who is signed in and as what, for screen readers: the account's row shows it. */}
            <span className="sr-only" data-testid="signed-in-as">
              {profile
                ? auth.rich("home.signedInAs", {
                    name: () => <bdi>{profile.full_name || profile.email}</bdi>,
                    email: () => <bdi>{profile.email}</bdi>,
                    workspace: () => <bdi>{workspaceName}</bdi>,
                    role: () => (
                      <span data-testid="active-role">{role ? auth(`roles.${role}`) : ""}</span>
                    ),
                  })
                : null}
            </span>
          </>
        }
        title={t.rich(`dash.${greetingAt(now)}`, { name: () => <bdi>{firstName}</bdi> })}
        actions={
          <>
            <Button variant="secondary" onClick={() => setCreating(true)}>
              <Icon icon={Target} name="Target" size={16} />
              {t("frame.newLead")}
            </Button>
            <NextLink href="/inbox" className={buttonClasses("action")}>
              <Icon icon={Inbox} name="Inbox" size={16} />
              {t("frame.openInbox")}
            </NextLink>
          </>
        }
      />
      {creating ? <LeadCreateDialog open onOpenChange={setCreating} /> : null}

      <AnswerWarnings manager={manager} />
      <CoexistenceWarnings manager={manager} />
      {!manager && allowanceExhausted(allowance) ? (
        <p
          className="m-0 rounded-lg border border-border bg-info-subtle px-4 py-3 text-sm text-text"
          data-testid="home-ai-paused"
        >
          {t("gates.allowance.member")}
        </p>
      ) : null}

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4 lg:gap-5">
        <CardBody query={unread} framed>
          {() => (
            <StatCard
              testId="home-unread"
              label={t("dash.unread")}
              icon={Mail}
              iconName="Mail"
              value={number(unread.data!.unread_messages)}
              sub={
                unread.data!.unread_conversations > 0
                  ? t("dash.unreadIn", { count: unread.data!.unread_conversations })
                  : t("dash.allRead")
              }
            />
          )}
        </CardBody>
        <CardBody query={conversations} framed>
          {() => (
            <StatCard
              testId={
                conversations.data!.items.length ? "home-conversations" : "home-conversations-empty"
              }
              label={t("home.conversations")}
              icon={Inbox}
              iconName="Inbox"
              value={pageCount(conversations.data!)}
            />
          )}
        </CardBody>
        {manager ? (
          <CardBody query={leads} framed>
            {() => (
              <StatCard
                testId="home-leads"
                label={t("dash.openLeads")}
                icon={Target}
                iconName="Target"
                value={number(leads.data!.open_leads)}
                sub={t("dash.totalLeads", { count: number(leads.data!.total) })}
              />
            )}
          </CardBody>
        ) : (
          <CardBody query={mine} framed>
            {() => (
              <StatCard
                testId="home-mine"
                label={t("dash.mine")}
                icon={UserRound}
                iconName="UserRound"
                value={pageCount(mine.data!)}
              />
            )}
          </CardBody>
        )}
        <CardBody query={connections} framed>
          {() => (
            <StatCard
              testId="home-channels"
              label={t("home.channels")}
              icon={RadioTower}
              iconName="RadioTower"
              value={number(connections.data!.filter((row) => row.status === "active").length)}
              sub={
                <NextLink href="/channels" className="text-primary">
                  {t("home.channelsLink")}
                </NextLink>
              }
            />
          )}
        </CardBody>
      </div>

      {manager ? <OnboardingChecklist /> : null}

      <div className="wasla-split grid items-start gap-5">
        <LeadBoard />
        <WaitingPanel />
      </div>
      {manager ? (
        <>
          <div className="wasla-split-start grid gap-5">
            <UsagePanel />
            <MessagesPanel />
          </div>
          <div className="grid gap-5 lg:grid-cols-3">
            <OwnerlessPanel />
            <AgentsPanel />
            <ActivityPanel />
          </div>
        </>
      ) : null}
    </div>
  );
}
