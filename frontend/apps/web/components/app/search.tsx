"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { useEffect, useState } from "react";

import { queryKey, unwrap } from "@wasla/api-client";
import { Avatar, CommandPanel, Icon, SearchTrigger, type CommandGroup } from "@wasla/ui";

import { contactHref } from "../../lib/customers/view";
import { checkSearch, DEFAULT_VIEW, inboxHref, SEARCH_DEBOUNCE_MS } from "../../lib/inbox/view";
import { leaveFor } from "../../lib/leave";
import { entriesFor } from "../../lib/navigation";
import { HOME_CONVERSATIONS } from "../../lib/stream-handlers";
import { whoOf } from "../inbox/people";
import { useSession } from "../session-provider";
import { useWorkspace } from "./workspace-context";

const FOUND = 5;

/**
 * Search from anywhere (Ctrl K / ⌘ K): the workspace's pages at once, its conversations and
 * customers from the API from two characters on. The term stays in memory, as in the inbox
 * (IL-05): never in the URL or in storage.
 */
export function GlobalSearch() {
  const t = useTranslations("app.frame");
  const nav = useTranslations("app.nav");
  const inbox = useTranslations("app.inbox");
  const customers = useTranslations("app.customers");
  const locale = useLocale();
  const router = useRouter();
  const { session } = useSession();
  const { scope, role, decision } = useWorkspace();
  const [open, setOpen] = useState(false);
  const [mac, setMac] = useState(false);
  const [typed, setTyped] = useState("");
  const [term, setTerm] = useState<string | null>(null);
  const check = checkSearch(typed);
  const next = check.kind === "ok" ? check.term : null;

  useEffect(() => {
    setMac(/mac|iphone|ipad/i.test(navigator.userAgent));
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase("en-US") === "k") {
        event.preventDefault();
        setOpen((value) => !value);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {
    if (!open) {
      setTyped("");
      setTerm(null);
      return;
    }
    const timer = setTimeout(() => setTerm(next), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [next, open]);

  const wanted = open && next !== null && !decision.fullState;
  // The words in the field are asked for once the typing rests. Until then nothing is known about
  // them, and what was found for the words before them is not theirs.
  const settled = wanted && term === next;
  const enabled = open && term !== null && !decision.fullState;
  const conversations = useQuery({
    queryKey: [...queryKey(scope, HOME_CONVERSATIONS), "search", term ?? ""],
    queryFn: ({ signal }) =>
      unwrap(
        session.api.GET("/api/v1/conversations", {
          params: { query: { q: term ?? "", status: "all", limit: FOUND } },
          signal,
        }),
      ),
    enabled,
  });
  const contacts = useQuery({
    queryKey: [...queryKey(scope, HOME_CONVERSATIONS), "search-customers", term ?? ""],
    queryFn: ({ signal }) =>
      unwrap(
        session.api.GET("/api/v1/contacts", {
          params: { query: { q: term ?? "", limit: FOUND } },
          signal,
        }),
      ),
    enabled,
  });

  const needle = typed.trim().toLocaleLowerCase(locale);
  const pages = entriesFor(role)
    .map((entry) => ({ entry, label: nav(entry.labelKey as "home") }))
    .filter(({ label }) => !needle || label.toLocaleLowerCase(locale).includes(needle));
  const groups: CommandGroup[] = [
    {
      key: "pages",
      label: t("pages"),
      items: pages.map(({ entry, label }) => ({
        key: entry.key,
        label,
        mark: <Icon icon={entry.icon} name={entry.iconName} size={16} />,
        onSelect: () => leaveFor(() => router.push(entry.route)),
      })),
    },
    {
      key: "conversations",
      label: t("conversations"),
      items: (settled ? (conversations.data?.items ?? []) : []).map((row) => {
        const who = whoOf(row) ?? inbox("unknownCustomer");
        return {
          key: `conversation-${row.id}`,
          label: <bdi>{who}</bdi>,
          detail: row.last_message?.excerpt ? (
            <bdi dir="auto">{row.last_message.excerpt}</bdi>
          ) : null,
          mark: <Avatar name={who} size="sm" />,
          onSelect: () => leaveFor(() => router.push(inboxHref(DEFAULT_VIEW, row.id))),
        };
      }),
    },
    {
      key: "customers",
      label: nav("contacts"),
      items: (settled ? (contacts.data?.items ?? []) : []).map((row) => {
        const who = row.display_name || row.wa_id || customers("contacts.unnamed");
        return {
          key: `customer-${row.id}`,
          label: <bdi>{who}</bdi>,
          detail: row.display_name && row.wa_id ? <bdi dir="ltr">{row.wa_id}</bdi> : null,
          mark: <Avatar name={who} size="sm" />,
          onSelect: () => leaveFor(() => router.push(contactHref(row.id))),
        };
      }),
    },
  ];
  const busy = wanted && (!settled || conversations.isFetching || contacts.isFetching);
  const failed = settled && (conversations.isError || contacts.isError);
  return (
    <>
      <SearchTrigger
        label={t("search")}
        shortcut={mac ? "⌘K" : "Ctrl K"}
        onOpen={() => setOpen(true)}
      />
      <CommandPanel
        open={open}
        onOpenChange={setOpen}
        title={t("searchTitle")}
        placeholder={t("search")}
        query={typed}
        onQueryChange={setTyped}
        groups={groups}
        busyText={busy ? t("searching") : failed ? t("loadError") : null}
        emptyText={check.kind === "too-short" ? inbox("search.tooShort") : t("searchEmpty")}
      />
    </>
  );
}
