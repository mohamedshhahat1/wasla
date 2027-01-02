"use client";

/**
 * Home's panels (ADR-206, the template's "Today"): the open leads by stage, the conversations
 * waiting for an answer, the period's usage, the messages by day, the leads nobody owns, the AI
 * agents and what the team did. Each reads its own data and fails alone (HM-01); the panels an
 * owner or administrator alone may read are not mounted for a member.
 */
import { useQueries, useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  Bot,
  ChartNoAxesColumn,
  ChevronRight,
  History,
  MessageCircle,
  TrendingUp,
  UserRoundX,
} from "lucide-react";
import NextLink from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { queryKey, unwrap } from "@wasla/api-client";
import {
  Avatar,
  BarLine,
  Board,
  BoardCard,
  BoardColumn,
  Button,
  buttonClasses,
  Card,
  CardHeader,
  CardRow,
  CardRows,
  Icon,
  LineSeries,
  Meter,
  RoundLinkIcon,
  roundLinkClasses,
  RowIcon,
  SegmentedControl,
  type BoardTone,
} from "@wasla/ui";

import { answers } from "../../lib/ai/agent-status";
import { LEADS } from "../../lib/customers/keys";
import { statusMoveBody } from "../../lib/customers/lead-form";
import { leadHref, leadsHref, OPEN_LEAD_STATUSES } from "../../lib/customers/view";
import { allowanceExhausted } from "../../lib/gates";
import { dayOf } from "../../lib/inbox/time";
import { agentHref } from "../../lib/knowledge/view";
import { nothingToShow } from "../../lib/read-failed";
import { hasWords } from "../../lib/team/activity";
import { activityKey } from "../../lib/team/keys";
import { appNow } from "../../lib/test-hooks";
import { AgentStatusBadge, useAgents } from "../ai/agents-list";
import { useLeadStatusMove } from "../customers/lead-status";
import { useNumber, usePeople, useTimes, type LeadRead } from "../customers/shared";
import { useMembers } from "../inbox/people";
import { useSession } from "../session-provider";
import { CardBody } from "./card-body";
import { useUnreadSummary, useWaiting } from "./waiting";
import { WaitingList } from "./waiting-list";
import { useWorkspace } from "./workspace-context";

/** The leads each stage shows; the rest are a link away. */
const STAGE_SIZE = 4;
const ROWS = 5;
const DAY_MS = 24 * 60 * 60 * 1000;

function RoundLink({ href, label }: { href: string; label: string }) {
  return (
    <NextLink href={href} aria-label={label} title={label} className={roundLinkClasses}>
      <RoundLinkIcon />
    </NextLink>
  );
}

function Quiet({ children }: { children: React.ReactNode }) {
  return <p className="m-0 py-3 text-md text-text-muted">{children}</p>;
}

/* ------------------------------------------------------------------ the leads by stage */

const STAGES: readonly { status: (typeof OPEN_LEAD_STATUSES)[number]; tone: BoardTone }[] = [
  { status: "new", tone: "muted" },
  { status: "contacted", tone: "apricot" },
  { status: "qualified", tone: "blue" },
  { status: "proposal", tone: "lilac" },
];

/** The stage after the lead's, only when the API says the lead may move there. */
function nextStage(lead: LeadRead): LeadRead["next_statuses"][number] | null {
  const order = ["new", "contacted", "qualified", "proposal", "won"] as const;
  const next = order[order.indexOf(lead.status as (typeof order)[number]) + 1];
  return next && lead.next_statuses.includes(next) ? next : null;
}

function StageCard({ lead, tone }: { lead: LeadRead; tone: BoardTone }) {
  const t = useTranslations("app.customers");
  const dash = useTranslations("app.dash");
  const times = useTimes();
  const { nameOf } = usePeople();
  const { move, notice } = useLeadStatusMove(lead);
  const next = nextStage(lead);
  const who = lead.name || t("leads.unnamed");
  return (
    <BoardCard
      name={who}
      tone={tone}
      title={
        <NextLink href={leadHref(lead.id)} className="text-text no-underline hover:underline">
          <bdi>{who}</bdi>
        </NextLink>
      }
      detail={
        lead.interest ? (
          <bdi dir="auto">{lead.interest}</bdi>
        ) : (
          times(lead.last_activity_at ?? lead.updated_at)?.time
        )
      }
      start={
        notice ? (
          <span role="alert" className="text-danger">
            {dash("moveFailed")}
          </span>
        ) : (
          <bdi>{nameOf(lead.assigned_to_id) ?? t("people.unassigned")}</bdi>
        )
      }
      action={
        next ? (
          <Button
            variant={tone === "muted" ? "soft" : "primary"}
            size="sm"
            busy={move.isPending}
            title={t(`status.moveTo.${next}` as "status.moveTo.new")}
            aria-label={`${t(`status.moveTo.${next}` as "status.moveTo.new")}: ${who}`}
            onClick={() => {
              if (!move.isPending) move.mutate(statusMoveBody(lead, next));
            }}
          >
            {t(`leadStatus.${next}` as "leadStatus.new")}
            <Icon icon={ArrowRight} name="ArrowRight" size={14} />
          </Button>
        ) : null
      }
    />
  );
}

export function LeadBoard() {
  const t = useTranslations("app.dash");
  const customers = useTranslations("app.customers");
  const { session } = useSession();
  const { scope } = useWorkspace();
  const number = useNumber();
  const stages = useQueries({
    queries: STAGES.map(({ status }) => ({
      queryKey: queryKey(scope, LEADS, { board: status }),
      queryFn: () =>
        unwrap(
          session.api.GET("/api/v1/leads", {
            params: { query: { status: [status], limit: STAGE_SIZE } },
          }),
        ),
    })),
  });
  const failed = stages.find(nothingToShow);
  const query = {
    isPending: stages.some((stage) => stage.isPending),
    isError: Boolean(failed),
    error: failed?.error,
    refetch: () => Promise.all(stages.map((stage) => stage.refetch())),
  };
  return (
    <Card as="div" className="min-w-0" data-testid="home-board">
      <CardHeader
        icon={Activity}
        iconName="Activity"
        title={t("board")}
        end={<RoundLink href="/leads" label={t("boardLink")} />}
      />
      <CardBody query={query}>
        {() => (
          <Board label={t("board")}>
            {STAGES.map(({ status, tone }, index) => {
              const page = stages[index]!.data!;
              const more = Boolean(page.next_cursor);
              return (
                <BoardColumn
                  key={status}
                  title={customers(`leadStatus.${status}`)}
                  tone={tone}
                  count={more ? `${number(page.items.length)}+` : number(page.items.length)}
                  footer={
                    page.items.length === 0 ? (
                      t("boardEmpty")
                    ) : more ? (
                      <NextLink
                        href={leadsHref({ status, source: null, assignee: null })}
                        className="text-text-muted"
                      >
                        {t("boardAll")}
                      </NextLink>
                    ) : null
                  }
                >
                  {page.items.map((lead) => (
                    <StageCard key={lead.id} lead={lead} tone={tone} />
                  ))}
                </BoardColumn>
              );
            })}
          </Board>
        )}
      </CardBody>
    </Card>
  );
}

/* ------------------------------------------------------------------ waiting on us */

export function WaitingPanel() {
  const t = useTranslations("app.dash");
  const frame = useTranslations("app.frame");
  const number = useNumber();
  const waiting = useWaiting();
  const unread = useUnreadSummary().data?.unread_messages ?? 0;
  return (
    <Card as="div" data-testid="home-waiting">
      <CardHeader
        icon={MessageCircle}
        iconName="MessageCircle"
        title={t("whatsapp")}
        end={unread > 0 ? t("waitingCount", { count: number(unread) }) : null}
      />
      <CardBody query={waiting}>
        {() =>
          waiting.data!.items.length ? (
            <WaitingList rows={waiting.data!.items} />
          ) : (
            <Quiet>{t("waitingNone")}</Quiet>
          )
        }
      </CardBody>
      <NextLink
        href="/inbox"
        className="wasla-press mt-5 flex min-h-control items-center justify-center gap-2 rounded-full bg-info-subtle text-control font-strong text-primary no-underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus"
      >
        {frame("openInbox")}
        <Icon icon={ChevronRight} name="ChevronRight" size={16} />
      </NextLink>
    </Card>
  );
}

/* ------------------------------------------------------------------ the period's usage */

export function UsagePanel() {
  const t = useTranslations("app");
  const number = useNumber();
  const { session } = useSession();
  const { scope, allowance } = useWorkspace();
  const usage = useQuery({
    queryKey: queryKey(scope, "usage"),
    queryFn: () => unwrap(session.api.GET("/api/v1/usage")),
  });
  return (
    <Card as="div" data-testid="home-usage">
      <CardHeader
        icon={ChartNoAxesColumn}
        iconName="ChartNoAxesColumn"
        title={t("dash.usageTitle")}
        end={<RoundLink href="/billing" label={t("nav.billing")} />}
      />
      <CardBody query={usage}>
        {() => {
          const counters = usage.data!.counters;
          const top = Math.max(
            counters.messages_received,
            counters.messages_sent,
            counters.ai_turns,
          );
          const limit = allowance?.limit ?? null;
          const used = limit === null ? null : Math.max(0, limit - (allowance?.remaining ?? 0));
          return (
            <div className="flex flex-col gap-5">
              <p className="m-0 flex flex-wrap items-baseline gap-3">
                <bdi className="wasla-tabular text-3xl leading-tight font-bold tracking-stat">
                  {number(counters.messages_received)}
                </bdi>
                <span className="text-control text-text-muted">{t("dash.usageLine")}</span>
              </p>
              <dl className="m-0 flex flex-col gap-4">
                <BarLine
                  label={t("home.usageMessagesIn")}
                  value={counters.messages_received}
                  valueText={number(counters.messages_received)}
                  max={top}
                />
                <BarLine
                  label={t("home.usageMessagesOut")}
                  value={counters.messages_sent}
                  valueText={number(counters.messages_sent)}
                  max={top}
                  tone="cyan"
                />
                <BarLine
                  label={t("home.aiTurns")}
                  value={counters.ai_turns}
                  valueText={number(counters.ai_turns)}
                  max={top}
                  tone="lilac"
                />
              </dl>
              {limit !== null && used !== null ? (
                <Meter
                  label={t("home.aiTurns")}
                  value={used}
                  max={limit}
                  valueText={t("home.aiTurnsValue", { used: number(used), limit: number(limit) })}
                  over={allowanceExhausted(allowance)}
                  overLabel={t("home.aiOver")}
                />
              ) : null}
            </div>
          );
        }}
      </CardBody>
    </Card>
  );
}

/* ------------------------------------------------------------------ messages by day */

const RECEIVED = ["message_received", "whatsapp_message_received"] as const;
const SENT = ["message_sent", "whatsapp_message_sent"] as const;

export function MessagesPanel() {
  const t = useTranslations("app.dash");
  const locale = useLocale();
  const number = useNumber();
  const { session } = useSession();
  const { scope } = useWorkspace();
  const [days, setDays] = useState<14 | 30>(14);
  const today = dayOf(new Date(appNow()).toISOString(), "UTC");
  const since = new Date(Date.parse(`${today}T00:00:00Z`) - (days - 1) * DAY_MS).toISOString();
  const series = useQuery({
    queryKey: queryKey(scope, "usage-daily", { since, messages: true }),
    queryFn: () =>
      unwrap(
        session.api.GET("/api/v1/usage/daily", {
          params: { query: { since, event_type: [...RECEIVED, ...SENT] } },
        }),
      ),
  });
  const format = new Intl.DateTimeFormat(`${locale}-u-nu-latn`, {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
  return (
    <Card as="div" className="min-w-0" data-testid="home-messages">
      <CardHeader
        icon={TrendingUp}
        iconName="TrendingUp"
        title={t("chart")}
        end={
          <SegmentedControl
            label={t("range")}
            value={String(days)}
            onChange={(value) => setDays(value === "30" ? 30 : 14)}
            options={[
              { value: "14", label: t("days14") },
              { value: "30", label: t("days30") },
            ]}
          />
        }
      />
      <CardBody query={series}>
        {() => {
          // The generic meters where the API counts them, else WhatsApp's own; never both.
          const rows = series.data!.points;
          const pick = (names: readonly string[]) =>
            names.find((name) => rows.some((row) => row.event_type === name)) ?? names[0];
          const [received, sent] = [pick(RECEIVED), pick(SENT)];
          const sum = (day: string, type: string | undefined) =>
            rows
              .filter((row) => row.day.slice(0, 10) === day && row.event_type === type)
              .reduce((total, row) => total + row.quantity, 0);
          const points = Array.from({ length: days }, (_, index) => {
            const at = new Date(Date.parse(since) + index * DAY_MS);
            const day = at.toISOString().slice(0, 10);
            return { label: format.format(at), first: sum(day, received), second: sum(day, sent) };
          });
          const total = points.reduce((all, point) => all + point.first + point.second, 0);
          return (
            <div className="flex flex-col gap-3">
              <p className="m-0 flex flex-wrap items-baseline gap-3">
                <bdi className="wasla-tabular text-3xl leading-tight font-bold tracking-stat">
                  {number(total)}
                </bdi>
                <span className="text-control text-text-muted">{t("chartLine", { days })}</span>
              </p>
              <LineSeries
                caption={t("chart")}
                points={points}
                firstLabel={t("received")}
                secondLabel={t("sent")}
                dayLabel={t("day")}
                ticks={[0, 0.25, 0.5, 0.75, 1].map((share) => Math.round(share * (days - 1)))}
                formatValue={number}
              />
            </div>
          );
        }}
      </CardBody>
    </Card>
  );
}

/* ------------------------------------------------------------------ the three small cards */

export function OwnerlessPanel() {
  const t = useTranslations("app.dash");
  const customers = useTranslations("app.customers");
  const times = useTimes();
  const { session } = useSession();
  const { scope } = useWorkspace();
  const leads = useQuery({
    queryKey: queryKey(scope, LEADS, { board: "ownerless" }),
    queryFn: () =>
      unwrap(
        session.api.GET("/api/v1/leads", {
          params: { query: { unassigned: true, status: [...OPEN_LEAD_STATUSES], limit: ROWS } },
        }),
      ),
  });
  return (
    <Card as="div">
      <CardHeader
        icon={UserRoundX}
        iconName="UserRoundX"
        title={t("ownerless")}
        end={
          <RoundLink
            href={leadsHref({ status: null, source: null, assignee: "none" })}
            label={t("boardLink")}
          />
        }
      />
      <CardBody query={leads}>
        {() =>
          leads.data!.items.length ? (
            <CardRows label={t("ownerless")}>
              {leads.data!.items.map((lead) => {
                const who = lead.name || customers("leads.unnamed");
                return (
                  <CardRow
                    key={lead.id}
                    mark={<Avatar name={who} size="sm" />}
                    title={<bdi>{who}</bdi>}
                    detail={
                      <>
                        {customers(`leadStatus.${lead.status}`)} ·{" "}
                        {times(lead.last_activity_at ?? lead.updated_at)?.time}
                      </>
                    }
                    end={
                      <NextLink
                        href={leadHref(lead.id)}
                        aria-label={`${t("open")}: ${who}`}
                        className={buttonClasses("soft", undefined, "sm")}
                      >
                        {t("open")}
                      </NextLink>
                    }
                  />
                );
              })}
            </CardRows>
          ) : (
            <Quiet>{t("ownerlessNone")}</Quiet>
          )
        }
      </CardBody>
    </Card>
  );
}

export function AgentsPanel() {
  const t = useTranslations("app.dash");
  const agents = useAgents();
  return (
    <Card as="div">
      <CardHeader
        icon={Bot}
        iconName="Bot"
        title={t("agents")}
        end={<RoundLink href="/ai/agents" label={t("agents")} />}
      />
      <CardBody query={agents}>
        {() =>
          agents.data!.length ? (
            <CardRows label={t("agents")}>
              {agents.data!.slice(0, ROWS).map((agent) => (
                <CardRow
                  key={agent.id}
                  mark={<Avatar name={agent.name} />}
                  title={
                    <NextLink
                      href={agentHref(agent.id)}
                      className="text-text no-underline hover:underline"
                    >
                      <bdi>{agent.name}</bdi>
                    </NextLink>
                  }
                  detail={answers(agent) ? t("answers") : null}
                  end={<AgentStatusBadge status={agent.status} />}
                />
              ))}
            </CardRows>
          ) : (
            <Quiet>{t("agentsNone")}</Quiet>
          )
        }
      </CardBody>
    </Card>
  );
}

export function ActivityPanel() {
  const t = useTranslations("app.dash");
  const settings = useTranslations("app.settings");
  const times = useTimes();
  const members = useMembers();
  const { session, profile } = useSession();
  const { scope } = useWorkspace();
  const activity = useQuery({
    queryKey: [...activityKey(scope), "home"],
    queryFn: () =>
      unwrap(session.api.GET("/api/v1/audit-logs", { params: { query: { limit: ROWS } } })),
  });
  return (
    <Card as="div">
      <CardHeader
        icon={History}
        iconName="History"
        title={t("activity")}
        end={<RoundLink href="/settings/activity" label={t("activityLink")} />}
      />
      <CardBody query={activity}>
        {() =>
          activity.data!.length ? (
            <CardRows label={t("activity")}>
              {activity.data!.map((entry) => {
                const actor =
                  entry.actor_kind === "system"
                    ? settings("activity.system")
                    : entry.actor_kind === "platform_staff"
                      ? settings("activity.platform")
                      : entry.actor_kind === "agent"
                        ? settings("activity.agent")
                        : entry.actor_id && entry.actor_id === profile?.id
                          ? settings("activity.you")
                          : ((entry.actor_id && members.byId.get(entry.actor_id)?.name) ??
                            entry.actor_label ??
                            settings("activity.former"));
                return (
                  <CardRow
                    key={entry.id}
                    mark={<RowIcon icon={Activity} iconName="Activity" />}
                    title={
                      <>
                        <bdi className="font-bold">{actor}</bdi>{" "}
                        <span className="font-normal">
                          {hasWords(entry.action)
                            ? settings(
                                `activity.actions.${entry.action}` as "activity.actions.member_invited",
                              )
                            : entry.action}
                        </span>
                      </>
                    }
                    detail={times(entry.occurred_at)?.time}
                  />
                );
              })}
            </CardRows>
          ) : (
            <Quiet>{t("activityNone")}</Quiet>
          )
        }
      </CardBody>
    </Card>
  );
}
