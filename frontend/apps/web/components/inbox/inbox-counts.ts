"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { queryKey, unwrap } from "@wasla/api-client";

import { HOME_CONVERSATIONS } from "../../lib/stream-handlers";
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

/** The numbers over the inbox: one read of the open conversations, counted here. */
export function useInboxCounts(): InboxCounts | null {
  const { session, profile } = useSession();
  const { scope } = useWorkspace();
  const number = useNumber();
  const page = useQuery({
    queryKey: [...queryKey(scope, HOME_CONVERSATIONS), "counts"],
    queryFn: () =>
      unwrap(session.api.GET("/api/v1/conversations", { params: { query: { limit: COUNTED } } })),
    placeholderData: keepPreviousData,
  });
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
