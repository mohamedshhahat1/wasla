/**
 * The loaded messages of one conversation, changed without reading them again: a message sent from
 * here, the messages that came since, a delivery mark (RT-01, RT-04). Their requests are answered in
 * any order; every message is shown, in the API's order, with the last mark reported for it.
 */
import type { QueryClient } from "@tanstack/react-query";

import type { QueryScope } from "@wasla/api-client";

import { messagesKey, ticksKey } from "./keys";

interface Message {
  id: string;
  status: string;
}
/** Each page is newest first, and the first page is the newest. */
interface Loaded<M> {
  pages: { items: M[] }[];
}

/** How many messages a catch-up asks for. */
export const CATCH_UP_PAGE = 50;

/**
 * Where a catch-up reads on from: the newest message a read brought. One sent from here is loaded as
 * soon as it is answered, when what the customer wrote just before it may not be loaded yet.
 */
export function newestRead<M extends Message>(
  data: Loaded<M> | undefined,
  sentFromHere: ReadonlySet<string>,
): M | undefined {
  return data?.pages[0]?.items.find((message) => !sentFromHere.has(message.id));
}

/** The messages after `from` - oldest first, as the API answers - in their place above it. */
export function withAfter<M extends Message, D extends Loaded<M>>(
  data: D,
  from: string,
  after: readonly M[],
): D {
  const [first, ...rest] = data.pages;
  const at = first?.items.findIndex((message) => message.id === from) ?? -1;
  // Read again from the top meanwhile, and `from` is further down: that read had them all.
  if (!first || at < 0) return data;
  const above = first.items.slice(0, at);
  // One already loaded stays as it is shown: its mark may be newer than this answer.
  const added = after.map((one) => above.find((message) => message.id === one.id) ?? one).reverse();
  const sentSince = above.filter((message) => !added.includes(message));
  const items = [...sentSince, ...added, ...first.items.slice(at)];
  return { ...data, pages: [{ ...first, items }, ...rest] };
}

/** A message sent from here, on top of the loaded ones. */
export function withSent<M extends Message, D extends Loaded<M>>(data: D, sent: M): D {
  const [first, ...rest] = data.pages;
  if (!first || data.pages.some((page) => page.items.some((message) => message.id === sent.id))) {
    return data;
  }
  return { ...data, pages: [{ ...first, items: [sent, ...first.items] }, ...rest] };
}

type Ticks = Record<string, string>;

/** A mark whose message is still on its way: a reply can be delivered before its answer is here. */
export function keepTick(
  client: QueryClient,
  scope: QueryScope,
  conversationId: string,
  messageId: string,
  status: string,
): void {
  if (!client.getQueryData(messagesKey(scope, conversationId))) return;
  client.setQueryData<Ticks>(ticksKey(scope, conversationId), (ticks) => ({
    ...ticks,
    [messageId]: status,
  }));
}

/** `message` with the mark reported while it was on its way. */
export function withTick<M extends Message>(
  client: QueryClient,
  scope: QueryScope,
  conversationId: string,
  message: M,
): M {
  const tick = client.getQueryData<Ticks>(ticksKey(scope, conversationId))?.[message.id];
  return tick ? { ...message, status: tick } : message;
}
