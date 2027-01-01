"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { queryKey, unwrap } from "@wasla/api-client";

import { unreadSummaryKey } from "../../lib/inbox/keys";
import { HOME_CONVERSATIONS } from "../../lib/stream-handlers";
import { useSession } from "../session-provider";
import { useWorkspace } from "./workspace-context";

/** How many waiting conversations the bell, home and the inbox's side panel show. */
export const PEEK_SIZE = 6;

/** The team's unread customer messages (UR-10): the frame's own query, read by who needs it. */
export function useUnreadSummary() {
  const { session } = useSession();
  const { scope, decision } = useWorkspace();
  return useQuery({
    queryKey: unreadSummaryKey(scope),
    queryFn: () => unwrap(session.api.GET("/api/v1/conversations/unread-summary")),
    enabled: Boolean(scope.workspaceId) && !decision.fullState,
  });
}

/**
 * The first conversations with unread messages. Under home's resource, so the live frames that
 * refresh home refresh it; the unread total in the key reads it again when a message is read.
 */
export function useWaiting(enabled = true) {
  const { session } = useSession();
  const { scope } = useWorkspace();
  const unread = useUnreadSummary().data?.unread_messages ?? 0;
  return useQuery({
    queryKey: [...queryKey(scope, HOME_CONVERSATIONS), "unread", unread],
    queryFn: () =>
      unwrap(
        session.api.GET("/api/v1/conversations", {
          params: { query: { unread: true, limit: PEEK_SIZE } },
        }),
      ),
    placeholderData: keepPreviousData,
    enabled,
  });
}
