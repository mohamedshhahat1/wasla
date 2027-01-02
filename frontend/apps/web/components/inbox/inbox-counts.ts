"use client";

import { useConversationCounts } from "../app/waiting";
import { useNumber } from "../customers/shared";

export interface InboxCounts {
  open: string;
  waiting: string;
  unread: string;
  mine: string;
  unassigned: string;
}

/** The numbers over the inbox, in the page's digits; null until they have been read. */
export function useInboxCounts(): InboxCounts | null {
  const number = useNumber();
  const counts = useConversationCounts().data;
  if (!counts) return null;
  return {
    open: number(counts.open),
    waiting: number(counts.awaiting_reply),
    unread: number(counts.unread),
    mine: number(counts.mine),
    unassigned: number(counts.unassigned),
  };
}
