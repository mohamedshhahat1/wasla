// @vitest-environment jsdom
/**
 * A change that happens while a screen is loading something is shown. EJ-11 lost one in frontend.yml
 * (an onboarding step during the page's first read); the same could happen on every screen:
 *  - TanStack Query joins an invalidation to a first read already on its way, which may have been
 *    answered before the change;
 *  - it drops a refresh when the next page is asked for, and the next page when a refresh starts;
 *  - a page or a refresh that lands puts back the data it started from, without what was written
 *    into it meanwhile: a delivery tick, a message that came or was sent.
 *
 * Every read here is answered from what is stored when it is sent, and lands when the test says.
 */
import {
  InfiniteQueryObserver,
  QueryObserver,
  useQueryClient,
  type QueryClient,
  type QueryKey,
} from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { queryKey } from "@wasla/api-client";
import type { StreamFrameOut } from "@wasla/api-client/stream";
import { messagesFor } from "@wasla/i18n";

import { Providers } from "../components/providers";
import {
  conversationKey,
  inboxPrefix,
  leadKey,
  messagesKey,
  unreadSummaryKey,
} from "../lib/inbox/keys";
import { loadMore } from "../lib/load-more";
import { createQueryClient } from "../lib/query-client";
import {
  Coalescer,
  handleFrame,
  HOME_CONVERSATIONS,
  refreshAfterGap,
  setCoalescer,
} from "../lib/stream-handlers";
import { bubbles, ConversationDouble, frame, OpenConversation, words } from "./conversation-double";
import { HeldApi, inApp, settle } from "./held-api";

const ID = ConversationDouble.id;
const scope = { workspaceId: "ws", sessionGeneration: 1 };

let api: HeldApi;
let client: QueryClient;
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({
  useSession: () => context.session,
  SessionProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));

beforeEach(() => {
  api = new HeldApi();
  client = createQueryClient();
  context.session = { session: { api: api.client } };
  context.workspace = { workspaceId: "ws", scope, liveState: { kind: "open" } };
  // What a live update asks for is asked right away, not when a burst has passed.
  setCoalescer(new Coalescer((run) => setTimeout(run, 0)));
});

afterEach(() => {
  cleanup();
  setCoalescer(new Coalescer());
});

const update = (one: StreamFrameOut) => handleFrame(one, { queryClient: client, scope });

/** A screen reading `key`; the answer to each read waits in `lands`. */
function screenReading(key: QueryKey, stored: { now: unknown }, on: QueryClient = client) {
  const lands: Array<(failed?: boolean) => void> = [];
  const observer = new QueryObserver(on, {
    queryKey: key,
    retry: false,
    queryFn: () => {
      const answer = stored.now;
      return new Promise((resolve, reject) => {
        lands.push((failed) => (failed ? reject(new Error("no answer")) : resolve(answer)));
      });
    },
  });
  observer.subscribe(() => undefined);
  return { lands, shown: () => observer.getCurrentResult().data };
}

describe("a live update during a screen's first read is shown", () => {
  const created = frame("message.created");
  const changed = (field: string) => frame("conversation.updated", { fields: [field] });
  const onboarding = frame("whatsapp.onboarding.updated", { connection_id: ID });

  it.each<[string, QueryKey, StreamFrameOut]>([
    ["a message, on home", queryKey(scope, HOME_CONVERSATIONS), created],
    ["a message, in the inbox list", [...inboxPrefix(scope), { status: null }, ""], created],
    ["a message, in the unread total", unreadSummaryKey(scope), created],
    ["a message, in the conversation's header", conversationKey(scope, ID), created],
    ["a conversation read by a colleague", unreadSummaryKey(scope), changed("read")],
    ["a conversation closed by a colleague", conversationKey(scope, ID), changed("status")],
    ["a new owner, in the lead panel", leadKey(scope, ID), changed("assignee")],
    ["an edited message", messagesKey(scope, ID), frame("message.revised", { message_id: "m1" })],
    ["a number's setup", queryKey(scope, "whatsapp-onboarding", { id: ID }), onboarding],
    ["a number's setup, in the channels list", queryKey(scope, "channel-connections"), onboarding],
    ["a number's setup, in the numbers list", queryKey(scope, "whatsapp-accounts"), onboarding],
  ])("%s", async (_what, key, one) => {
    const stored = { now: "before" };
    const page = screenReading(key, stored);
    stored.now = "after";
    update(one);
    await settle();
    page.lands[0]!();
    await settle();
    // The first answer is on screen while the second is on its way: nobody waits longer.
    expect(page.shown()).toBe("before");
    page.lands[1]?.();
    await settle();
    expect(page.shown()).toBe("after");
    expect(page.lands).toHaveLength(2);
  });

  it("after the connection was down, on every screen still loading", async () => {
    const keys = [
      [...inboxPrefix(scope), { status: null }, ""],
      unreadSummaryKey(scope),
      conversationKey(scope, ID),
      leadKey(scope, ID),
    ];
    const stored = { now: "before" };
    const pages = keys.map((key) => screenReading(key, stored));
    stored.now = "after";
    refreshAfterGap(client, scope, ID);
    for (const page of pages) page.lands[0]!();
    await settle();
    for (const page of pages) page.lands[1]?.();
    await settle();
    expect(pages.map((page) => page.shown())).toEqual(keys.map(() => "after"));
  });
});

describe("an invalidation during a first read", () => {
  const key = queryKey(scope, "members");

  it("reads once more however many there were, so a busy workspace still loads", async () => {
    const stored = { now: "0" };
    const page = screenReading(key, stored);
    for (let change = 1; change <= 10; change += 1) {
      stored.now = String(change);
      void client.invalidateQueries({ queryKey: key });
    }
    expect(page.lands).toHaveLength(1);
    page.lands[0]!();
    await settle();
    expect(page.lands).toHaveLength(2);
    page.lands[1]!();
    await settle();
    expect(page.shown()).toBe("10");
    expect(page.lands).toHaveLength(2);
  });

  it("is over, for whoever waits for it, only when the change is shown", async () => {
    const stored = { now: "before" };
    const page = screenReading(key, stored);
    stored.now = "after";
    let shownWhenOver: unknown = null;
    void client.invalidateQueries({ queryKey: key }).then(() => {
      shownWhenOver = page.shown();
    });
    page.lands[0]!();
    await settle();
    expect(shownWhenOver).toBeNull();
    page.lands[1]!();
    await settle();
    expect(shownWhenOver).toBe("after");
  });

  it("adds nothing when the first read fails: the screen says so and offers a retry", async () => {
    const page = screenReading(key, { now: "before" });
    void client.invalidateQueries({ queryKey: key });
    page.lands[0]!(true);
    await settle();
    expect(page.lands).toHaveLength(1);
    expect(client.getQueryState(key)?.status).toBe("error");
  });

  it("leaves a loaded screen as the library has it: one new read, at once", async () => {
    const stored = { now: "before" };
    const page = screenReading(key, stored);
    page.lands[0]!();
    await settle();
    stored.now = "after";
    void client.invalidateQueries({ queryKey: key });
    expect(page.lands).toHaveLength(2);
    page.lands[1]!();
    await settle();
    expect(page.shown()).toBe("after");
    expect(page.lands).toHaveLength(2);
  });

  it("holds on every screen: the app's own provider gives them this client", async () => {
    let given: QueryClient | null = null;
    function Screen() {
      given = useQueryClient();
      return null;
    }
    render(
      <NextIntlClientProvider locale="en" messages={messagesFor("en")} timeZone="UTC">
        <Providers locale="en" dir="ltr">
          <Screen />
        </Providers>
      </NextIntlClientProvider>,
    );
    const stored = { now: "before" };
    const page = screenReading(key, stored, given!);
    stored.now = "after";
    void given!.invalidateQueries({ queryKey: key });
    page.lands[0]!();
    await settle();
    page.lands[1]?.();
    await settle();
    expect(page.shown()).toBe("after");
  });
});

describe('"Load more" beside a refresh of the same list', () => {
  const key: QueryKey = queryKey(scope, "lead-notes", { id: ID });
  let stored: string[][];
  let lands: Array<() => void>;
  let list: InfiniteQueryObserver<string[], Error, { pages: string[][] }, QueryKey, number>;
  const landAll = async () => {
    for (let left = 10; lands.length && left > 0; left -= 1) {
      lands.shift()!();
      await settle();
    }
  };

  beforeEach(async () => {
    stored = [["note 1"], ["note 0"], ["the first note"]];
    lands = [];
    list = new InfiniteQueryObserver(client, {
      queryKey: key,
      initialPageParam: 0,
      queryFn: ({ pageParam }) => {
        const answer = [...stored[pageParam]!];
        return new Promise<string[]>((resolve) => lands.push(() => resolve(answer)));
      },
      getNextPageParam: (_last, pages) => (pages.length < stored.length ? pages.length : null),
    });
    list.subscribe(() => undefined);
    await landAll();
    expect(list.getCurrentResult().data?.pages).toHaveLength(1);
  });

  const noteAdded = () => {
    stored[0] = ["note 2", "note 1"];
    void client.invalidateQueries({ queryKey: key });
  };

  it("shows the note just added and one more page, however often it is pressed", async () => {
    noteAdded();
    void loadMore(list.getCurrentResult());
    void loadMore(list.getCurrentResult());
    await landAll();
    expect(list.getCurrentResult().data?.pages).toEqual([["note 2", "note 1"], ["note 0"]]);
  });

  it("shows both when the note comes while the page loads", async () => {
    void loadMore(list.getCurrentResult());
    noteAdded();
    await landAll();
    expect(list.getCurrentResult().data?.pages).toEqual([["note 2", "note 1"], ["note 0"]]);
  });

  it("asks once when nothing else is on its way", async () => {
    void loadMore(list.getCurrentResult());
    await settle();
    expect(lands).toHaveLength(1);
    await landAll();
    expect(list.getCurrentResult().data?.pages).toEqual([["note 1"], ["note 0"]]);
  });
});

describe("the open conversation", () => {
  const { messages: MESSAGES } = ConversationDouble.requests;
  let conversation: ConversationDouble;

  beforeEach(() => {
    conversation = new ConversationDouble(api);
  });

  const open = async () => {
    render(<OpenConversation />, { wrapper: inApp(client) });
    await settle();
  };
  /** The next answer to a read of the messages waits; the ones asked for last land first. */
  const whileLoading = async (happens: () => void) => {
    await settle();
    happens();
    await settle();
    await api.landLatestFirst();
  };
  const loadEarlier = () =>
    fireEvent.click(screen.getByRole("button", { name: "Load earlier messages" }));
  const reply = (text: string) => {
    fireEvent.change(document.querySelector("textarea")!, { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
  };
  const newestMark = () =>
    bubbles().at(-1)!.querySelector("[data-delivery]")!.getAttribute("data-delivery");
  const ALL = [1, 2, 3, 4].map((minute) => `Words of m${minute}`);

  it("shows a message that came while its messages were read for the first time", async () => {
    api.hold(MESSAGES);
    await open();
    await whileLoading(() => {
      conversation.arrive();
      update(frame("message.created"));
    });
    expect(words()).toEqual(["Words of m4", "Words of m5"]);
  });

  it("shows a delivery reported while its messages were read for the first time", async () => {
    api.hold(MESSAGES);
    await open();
    await whileLoading(() => {
      conversation.messages[0]!.status = "read";
      update(frame("message.status", { message_id: "m4", status: "read" }));
    });
    expect(newestMark()).toBe("read");
  });

  it("keeps a message that comes while earlier ones load", async () => {
    await open();
    api.hold(MESSAGES);
    loadEarlier();
    await whileLoading(() => {
      conversation.arrive();
      update(frame("message.created"));
    });
    expect(words()).toEqual([...ALL, "Words of m5"]);
  });

  it("keeps a message sent while earlier ones load", async () => {
    await open();
    api.hold(MESSAGES);
    loadEarlier();
    await whileLoading(() => reply("Just typed"));
    expect(words()).toEqual([...ALL, "Just typed"]);
  });

  it("shows what the customer wrote just before a reply was stored", async () => {
    await open();
    // The customer's message is stored first; the news of it arrives after the reply's answer.
    conversation.arrive();
    reply("Just typed");
    await settle();
    update(frame("message.created"));
    await settle();
    expect(words()).toEqual(["Words of m3", "Words of m4", "Words of m5", "Just typed"]);
  });

  it("keeps the reply in view when a message is shown above it", async () => {
    // jsdom lays nothing out: here every bubble is 100 px high.
    const height = vi
      .spyOn(Element.prototype, "scrollHeight", "get")
      .mockImplementation(() => bubbles().length * 100);
    await open();
    conversation.arrive();
    reply("Just typed");
    await settle();
    update(frame("message.created"));
    await settle();
    expect(document.querySelector("[data-thread]")!.scrollTop).toBe(400);
    height.mockRestore();
  });

  it("shows two of them in the order they were stored, whichever read lands first", async () => {
    await open();
    api.hold(MESSAGES);
    conversation.arrive();
    update(frame("message.created"));
    reply("Just typed");
    await settle();
    conversation.arrive();
    update(frame("message.created"));
    await settle();
    await api.landLatestFirst();
    expect(words()).toEqual([
      "Words of m3",
      "Words of m4",
      "Words of m5",
      "Just typed",
      "Words of m7",
    ]);
  });

  it("shows a delivery reported before the answer to the reply itself", async () => {
    const { send: SEND } = ConversationDouble.requests;
    await open();
    api.hold(SEND);
    reply("Just typed");
    await settle();
    update(frame("message.status", { message_id: "m5", status: "read" }));
    await api.land("first", SEND);
    expect(words()).toEqual(["Words of m3", "Words of m4", "Just typed"]);
    expect(newestMark()).toBe("read");
  });

  it("shows a delivery reported while the message itself is on its way", async () => {
    await open();
    api.hold(MESSAGES);
    await whileLoading(() => {
      conversation.arrive();
      update(frame("message.created"));
      update(frame("message.status", { message_id: "m5", status: "read" }));
    });
    expect(words()).toEqual(["Words of m3", "Words of m4", "Words of m5"]);
    expect(newestMark()).toBe("read");
  });

  it("keeps a delivery reported while earlier messages load", async () => {
    await open();
    api.hold(MESSAGES);
    loadEarlier();
    await whileLoading(() => {
      update(frame("message.status", { message_id: "m4", status: "read" }));
    });
    expect(words()).toEqual(ALL);
    expect(newestMark()).toBe("read");
  });
});
