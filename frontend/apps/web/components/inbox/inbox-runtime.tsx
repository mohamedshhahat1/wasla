"use client";

/**
 * What the inbox keeps per tab while it is open (FE-4): the send queue (CP-02), the media registry
 * and its three-at-a-time gate (TH-04), the stream's two inbox reactions (RT-01, RT-03) and the
 * polling fallback (RT-04). Mounted inside the workspace's frame, so a switch or a sign-out
 * unmounts it - every object URL is revoked, every pending bubble and draft let go.
 */
import { useQueryClient, type InfiniteData } from "@tanstack/react-query";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { ApiError, unwrap, type components } from "@wasla/api-client";

import { applyChange } from "../../lib/apply-change";
import { messagesKey, unreadSummaryKey } from "../../lib/inbox/keys";
import {
  catchUpWait,
  downSince,
  mayPass,
  pollInterval,
  shouldPoll,
  StreamWatch,
} from "../../lib/inbox/live";
import { countingUrls, Gate, MediaRegistry, type CountingUrls } from "../../lib/inbox/media";
import { SendQueue } from "../../lib/inbox/send-queue";
import { CATCH_UP_PAGE, newestRead, withAfter, withTick } from "../../lib/inbox/transcript";
import { refreshAfterGap, refreshInboxLists, registerInboxHooks } from "../../lib/stream-handlers";
import { appNow, hooksOn } from "../../lib/test-hooks";
import { useWorkspace } from "../app/workspace-context";
import { useSession } from "../session-provider";

type MessageRead = components["schemas"]["MessageRead"];
type MessagePage = { items: MessageRead[]; next_cursor: string | null };

export interface InboxRuntime {
  queue: SendQueue;
  media: MediaRegistry;
  gate: Gate;
  /** The open view's poll interval, from the list's `poll_after_seconds`. */
  setPollAfter: (seconds: number | null) => void;
  /** The conversation on screen, so a poll and a gap know what to read. */
  setOpenConversation: (id: string | null) => void;
  /** Fetch the messages after the newest loaded one and append them (RT-01, RT-04). */
  catchUp: (conversationId: string) => Promise<void>;
}

const Context = createContext<InboxRuntime | null>(null);

export function useInboxRuntime(): InboxRuntime {
  const value = useContext(Context);
  if (!value) throw new Error("useInboxRuntime outside InboxRuntimeProvider");
  return value;
}

declare global {
  interface Window {
    /** IJ-05's counter of object URLs, in a hooks build only. */
    __waslaFe4?: { urls: () => { created: number; revoked: number }; registry: () => number };
  }
}

function urlApi(): CountingUrls {
  const base = {
    createObjectURL: (blob: Blob) => URL.createObjectURL(blob),
    revokeObjectURL: (url: string) => URL.revokeObjectURL(url),
  };
  return countingUrls(base);
}

function visible(): boolean {
  return typeof document === "undefined" || document.visibilityState === "visible";
}

export function InboxRuntimeProvider({ children }: { children: ReactNode }) {
  const { session } = useSession();
  const { scope, liveState } = useWorkspace();
  const queryClient = useQueryClient();

  const [runtime] = useState(() => {
    const urls = urlApi();
    return {
      urls,
      queue: new SendQueue(),
      media: new MediaRegistry(urls),
      gate: new Gate(),
    };
  });
  const openRef = useRef<string | null>(null);
  const pollAfterRef = useRef<number | null>(null);

  const catchUp = useMemo(
    () => async (conversationId: string) => {
      const key = messagesKey(scope, conversationId);
      const from = newestRead(
        queryClient.getQueryData<InfiniteData<MessagePage, string | null>>(key),
        runtime.queue.settledIds(),
      );
      if (!from) {
        await queryClient.invalidateQueries({ queryKey: key });
        return;
      }
      const page = await unwrap(
        session.api.GET("/api/v1/conversations/{conversation_id}/messages", {
          params: {
            path: { conversation_id: conversationId },
            query: { after: from.id, limit: CATCH_UP_PAGE },
          },
        }),
      );
      if (!page.items.length) return;
      // The oldest ones come first: a full page may not have the newest.
      if (page.items.length === CATCH_UP_PAGE) {
        await queryClient.invalidateQueries({ queryKey: key });
        return;
      }
      const after = page.items.map((item) => withTick(queryClient, scope, conversationId, item));
      applyChange<InfiniteData<MessagePage, string | null>>(queryClient, key, (current) =>
        withAfter(current, from.id, after),
      );
      runtime.queue.reconcile(page.items.map((item) => item.id));
    },
    [queryClient, scope, session, runtime.queue],
  );

  // A catch-up that did not get through is asked again, later each time, while its conversation is on
  // the screen: the message it was sent for is already announced, and nothing else would bring it.
  const again = useRef<ReturnType<typeof setTimeout> | null>(null);
  const catchUpSurely = useMemo(() => {
    const run = (conversationId: string, tries: number): void => {
      if (again.current) clearTimeout(again.current);
      again.current = null;
      catchUp(conversationId).catch((error: unknown) => {
        // Refused, not lost: asking again would be refused again.
        if (!mayPass(error instanceof ApiError ? error.status : null)) return;
        if (openRef.current !== conversationId || again.current) return;
        again.current = setTimeout(() => {
          again.current = null;
          if (openRef.current === conversationId) run(conversationId, tries + 1);
        }, catchUpWait(tries));
      });
    };
    return (conversationId: string) => run(conversationId, 1);
  }, [catchUp]);
  useEffect(
    () => () => {
      if (again.current) clearTimeout(again.current);
    },
    [],
  );

  // RT-03: refetch from the top - the lists' first pages, the open conversation, its newest page.
  const gap = useMemo(
    () => () => refreshAfterGap(queryClient, scope, openRef.current),
    [queryClient, scope],
  );

  useEffect(() => registerInboxHooks({ catchUp: catchUpSurely, gap }), [catchUpSurely, gap]);

  // A reconnect, or the first open after the inbox saw the stream closed, is a possible gap
  // (RT-03, FEF-37).
  const watch = useRef(new StreamWatch());
  const liveKind = useRef(liveState.kind);
  const down = useRef<number | null>(null);
  useEffect(() => {
    liveKind.current = liveState.kind;
    down.current = downSince(down.current, liveState.kind, appNow());
    if (watch.current.next(liveState.kind)) gap();
  }, [liveState, gap]);

  // RT-04: poll while the stream is down past its quiet period; never in a hidden tab. The timer is
  // not restarted by the stream's reconnect attempts - it reads the state when it fires.
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    const tick = () => {
      const since = down.current;
      if (
        since !== null &&
        shouldPoll({ stream: liveKind.current, since, now: appNow(), visible: visible() })
      ) {
        refreshInboxLists(queryClient, scope);
        // The unread total moves with the lists (FEF-37): no frame updates it while down.
        void queryClient.invalidateQueries({ queryKey: unreadSummaryKey(scope) });
        const open = openRef.current;
        if (open) void catchUp(open).catch(() => undefined);
      }
      timer = setTimeout(tick, pollInterval(pollAfterRef.current));
    };
    timer = setTimeout(tick, pollInterval(pollAfterRef.current));
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [queryClient, scope, catchUp]);

  // TH-04: every object URL goes on page hide and when the inbox unmounts (sign-out, switch).
  useEffect(() => {
    const { media, queue } = runtime;
    const onHide = () => media.revokeAll();
    window.addEventListener("pagehide", onHide);
    if (hooksOn()) {
      window.__waslaFe4 = {
        urls: () => ({ created: runtime.urls.created, revoked: runtime.urls.revoked }),
        registry: () => media.size,
      };
    }
    return () => {
      window.removeEventListener("pagehide", onHide);
      media.revokeAll();
      queue.clear();
    };
  }, [runtime]);

  const value = useMemo<InboxRuntime>(
    () => ({
      queue: runtime.queue,
      media: runtime.media,
      gate: runtime.gate,
      setPollAfter: (seconds) => {
        pollAfterRef.current = seconds;
      },
      setOpenConversation: (id) => {
        openRef.current = id;
      },
      catchUp,
    }),
    [runtime, catchUp],
  );

  return <Context.Provider value={value}>{children}</Context.Provider>;
}
