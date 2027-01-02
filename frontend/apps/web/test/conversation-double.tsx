/**
 * The open conversation over a `HeldApi`: a conversation, its messages two to a page, and what the
 * header and the composer do to them. For the timing tests, which decide when an answer lands. The
 * file that uses it mocks the session and the workspace.
 */
import type { ReactNode } from "react";

import type { StreamFrameOut } from "@wasla/api-client/stream";

import { ConversationPane } from "../components/inbox/conversation-pane";
import { InboxRuntimeProvider } from "../components/inbox/inbox-runtime";
import type { ConversationRead } from "../components/inbox/people";
import { Refusal, type HeldApi } from "./held-api";

const ID = "22222222-2222-4222-8222-222222222222";
const PATH = "/api/v1/conversations/{conversation_id}";

const message = (minute: number, body = `Words of m${minute}`) => ({
  id: `m${minute}`,
  conversation_id: ID,
  body,
  kind: "text",
  direction: "outbound",
  origin: "human",
  status: "sent",
  sent_by_id: null,
  created_at: `2026-11-01T10:0${minute}:00Z`,
  media: [] as unknown[],
});

export class ConversationDouble {
  static readonly id = ID;
  static readonly colleague = {
    user_id: "33333333-3333-4333-8333-333333333333",
    full_name: "Test Colleague",
    email: "colleague@example.test",
    status: "active",
  };
  static readonly requests = {
    read: `GET ${PATH}`,
    messages: `GET ${PATH}/messages`,
    send: `POST ${PATH}/messages`,
    template: `POST ${PATH}/messages/template`,
    mode: `POST ${PATH}/mode`,
    assign: `POST ${PATH}/assignment`,
    close: `POST ${PATH}/close`,
  };

  stored = {
    id: ID,
    contact_id: ID,
    connection_id: ID,
    account_id: ID,
    channel: "whatsapp",
    status: "open",
    mode: "ai",
    priority: "normal",
    assigned_to_id: null,
    created_at: "2026-11-01T10:00:00Z",
    participant: { id: ID, display_name: "Test Customer", handle: null },
    reply_policy: { free_text_allowed: true, templates: true, text_limit: 4096 },
    unread_count: 0,
  } as unknown as ConversationRead;
  /** Newest first, as the API answers. */
  messages = [message(4), message(3), message(2), message(1)];

  constructor(api: HeldApi) {
    const { read, messages, send, mode, assign, close } = ConversationDouble.requests;
    const change = (next: Partial<ConversationRead>) => (this.stored = { ...this.stored, ...next });
    api.routes[read] = () => this.stored;
    api.routes[mode] = ({ body }) => change(body);
    api.routes[close] = () => change({ status: "closed" });
    // Refused when it is no longer with whom the person saw (CX-02).
    api.routes[assign] = ({ body }) =>
      body["expected_assigned_to_id"] === (this.stored.assigned_to_id ?? null)
        ? change({ assigned_to_id: body["assigned_to_id"] as string | null })
        : new Refusal(409, "stale_assignment");
    api.routes[messages] = ({ query }) => {
      const at = (id: unknown) => this.messages.findIndex((item) => item.id === id);
      // What came after a message is answered oldest first.
      if (query["after"]) {
        return { items: this.messages.slice(0, at(query["after"])).reverse(), next_cursor: null };
      }
      const from = query["cursor"] ? at(query["cursor"]) + 1 : 0;
      const items = this.messages.slice(from, from + 2);
      return { items, next_cursor: from + 2 < this.messages.length ? items.at(-1)!.id : null };
    };
    api.routes[send] = ({ body }) => this.arrive(String(body["body"]));
    api.routes["GET /api/v1/workspace/members"] = () => ({
      members: [ConversationDouble.colleague],
    });
    api.routes["GET /api/v1/channel-connections"] = () => [];
    api.routes["GET /api/v1/whatsapp/accounts"] = () => ({ accounts: [] });
  }

  /** One more message is stored. */
  arrive(body?: string) {
    const next = message(this.messages.length + 1, body);
    this.messages = [next, ...this.messages];
    return next;
  }
}

/** `look="away"`: the inbox stays open on another conversation, as when the person picks one. */
export function OpenConversation({ look }: { look?: "away" }): ReactNode {
  return (
    <InboxRuntimeProvider>
      <ConversationPane
        key={look ?? "here"}
        id={ID}
        inView
        onBack={null}
        onShowPanel={() => undefined}
        panelShown
        onClosedUnread={() => undefined}
      />
    </InboxRuntimeProvider>
  );
}

/** The bubbles on screen, oldest first. */
export const bubbles = () => [
  ...document.querySelectorAll<HTMLElement>("[data-thread] [data-bubble]"),
];
export const words = () =>
  bubbles().map((bubble) => bubble.querySelector("[data-message-text]")?.textContent);

export const frame = (type: string, data: Record<string, unknown> = {}): StreamFrameOut => ({
  type,
  id: "1-0",
  data: { conversation_id: ID, ...data },
});
