"use client";

/** Who an activity was done by, and on what, in words (AL-01) - the log's page and Home's card. */
import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import type { ReactNode } from "react";

import { unwrap, type components } from "@wasla/api-client";

import { targetOf } from "../../lib/team/activity";
import { useWorkspace } from "../app/workspace-context";
import { billingKey } from "../billing/shared";
import { useMembers } from "../inbox/people";
import { useSession } from "../session-provider";

type Entry = components["schemas"]["AuditEntryRead"];

/**
 * The sentence speaks of a person by name, the viewer too ("Mona (you)"): its verb is in the third
 * person, which "you" does not take in Arabic, French or Turkish. The name is isolated by itself,
 * so "(you)" follows it in the page's direction whatever script the name is in.
 */
export function useActor(): (entry: Entry) => ReactNode {
  const t = useTranslations("app.settings.activity");
  const members = useMembers();
  const { profile } = useSession();
  return (entry) => {
    if (entry.actor_kind === "system") return t("system");
    if (entry.actor_kind === "platform_staff") return t("platform");
    if (entry.actor_kind === "agent") return t("agent");
    if (entry.actor_id && entry.actor_id === profile?.id) {
      return t.rich("you", { name: () => <bdi>{profile.full_name || profile.email}</bdi> });
    }
    const known = entry.actor_id ? members.byId.get(entry.actor_id)?.name : undefined;
    return known ?? entry.actor_label ?? t("former");
  };
}

/**
 * A tool, a plan or a channel is kept as its code: its word, or nothing - the sentence already says
 * what was done. The plans' names are read only when an entry is about a plan.
 */
export function useTargetWord(entries: readonly Entry[]): (entry: Entry) => string | null {
  const ai = useTranslations("app.ai.tools");
  const inbox = useTranslations("app.inbox.channel");
  const { session } = useSession();
  const { scope } = useWorkspace();
  const plans = useQuery({
    queryKey: billingKey(scope, "plans"),
    queryFn: () => unwrap(session.api.GET("/api/v1/billing/plans")),
    enabled: entries.some((entry) => targetOf(entry)?.kind === "plan"),
  });
  return (entry) => {
    const target = targetOf(entry);
    if (!target) return null;
    if (target.kind === "text") return target.text;
    if (target.kind === "plan") {
      return plans.data?.find((plan) => plan.code === target.code)?.name ?? null;
    }
    if (target.kind === "tool") {
      const key = `${target.code}.label` as "search_knowledge.label";
      return ai.has(key) ? ai(key) : null;
    }
    const key = target.code as "whatsapp";
    return inbox.has(key) ? inbox(key) : null;
  };
}
