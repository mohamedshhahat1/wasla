"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { queryKey, unwrap } from "@wasla/api-client";

import { HOME_CONVERSATIONS } from "../../lib/stream-handlers";
import { PEEK_SIZE, useWaiting } from "../app/waiting";
import { useWorkspace } from "../app/workspace-context";
import { useNumber } from "../customers/shared";
import { useSession } from "../session-provider";

/** The API's largest page: what is counted, with "+" when there is more. */
const COUNTED = 100;

export interface InboxCounts {
  open: string;
  unread: string;
  mine: string;
  unassigned: string;
}

/** One read of the open conversations: the counts and the waiting list are both taken from it. */
function useOpenPage() {
  const { session } = useSession();
  const { scope } = useWorkspace();
  return useQuery({
    queryKey: [...queryKey(scope, HOME_CONVERSATIONS), "counts"],
    queryFn: () =>
      unwrap(session.api.GET("/api/v1/conversations", { params: { query: { limit: COUNTED } } })),
    placeholderData: keepPreviousData,
  });
}

/**
 * The first conversations waiting for an answer, from the same read; asked for by themselves only
 * when that read is cut short before it holds enough of them.
 */
export function useInboxWaiting() {
  const page = useOpenPage().data;
  const rows = page?.items.filter((row) => (row.unread_count ?? 0) > 0).slice(0, PEEK_SIZE);
  const short = Boolean(page?.next_cursor) && (rows?.length ?? 0) < PEEK_SIZE;
  const asked = useWaiting(short).data?.items;
  return short ? asked : rows;
}

/** The numbers over the inbox, counted here. */
export function useInboxCounts(): InboxCounts | null {
  const { profile } = useSession();
  const number = useNumber();
  const page = useOpenPage();
  if (!page.data) return null;
  const rows = page.data.items;
  const more = page.data.next_cursor ? "+" : "";
  const count = (test: (row: (typeof rows)[number]) => boolean) =>
    `${number(rows.filter(test).length)}${more}`;
  return {
    open: count(() => true),
    unread: count((row) => (row.unread_count ?? 0) > 0),
    mine: count((row) => row.assigned_to_id !== null && row.assigned_to_id === profile?.id),
    unassigned: count((row) => row.assigned_to_id === null),
  };
}
