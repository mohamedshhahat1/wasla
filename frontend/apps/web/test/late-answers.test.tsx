// @vitest-environment jsdom
/**
 * An answer that lands after the person moved on: the thing was made, and the lists say so, but the
 * answer no longer closes a dialog opened since, clears what is being typed in it, or leads the
 * person away from where they went.
 */
import type { QueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UiProvider } from "@wasla/ui";

import { AgentsList } from "../components/ai/agents-list";
import { ConnectAdapterPage } from "../components/app/channels/connect-adapter";
import { ConnectionDetail } from "../components/app/channels/connection-detail";
import { PaymentMethodsPage } from "../components/billing/payment-methods";
import { LeadsList } from "../components/customers/leads-list";
import { InboxScreen } from "../components/inbox/inbox-screen";
import { BaseDetail } from "../components/knowledge/base-detail";
import { KnowledgeHome } from "../components/knowledge/knowledge-home";
import { InvitationsPage } from "../components/team/invitations-page";
import { dayEnd, dayStart } from "../lib/knowledge/validity";
import { ConversationDouble, OpenConversation } from "./conversation-double";
import { HeldApi, inApp, Refusal, settle } from "./held-api";
import {
  AGENT,
  BASE,
  button,
  clientInAHurry,
  field,
  ID,
  LEAD,
  ownersWorkspace,
  routesFor,
  signedIn,
  type,
} from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const push = vi.fn();
const address: { id: string | undefined } = { id: undefined };
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: (href: string): void => void push(href) };
  const search = new URLSearchParams();
  return {
    useRouter: () => router,
    usePathname: () => "/",
    useSearchParams: () => search,
    useParams: () => ({ id: address.id }),
  };
});

beforeEach(() => {
  push.mockReset();
  address.id = undefined;
  api = new HeldApi();
  client = clientInAHurry();
  context.session = signedIn(api);
  context.workspace = ownersWorkspace;
  routesFor(api);
});
afterEach(() => {
  cleanup();
  client.clear();
});

const show = async (screenOf: ReactNode) => {
  const shown = render(screenOf, { wrapper: inApp(client) });
  await settle();
  return shown;
};
const dialog = () => screen.getByRole("dialog");
const press = async (target: Element) => {
  fireEvent.click(target);
  await settle();
};
const action = (name: string) => document.querySelector(`[data-action="${name}"]`)!;

describe("a form closed while it was being sent", () => {
  it("does not lead to the agent it made, nor clear the one begun since", async () => {
    const CREATE = "POST /api/v1/agents";
    api.routes[CREATE] = () => AGENT;
    api.hold(CREATE);
    await show(<AgentsList />);
    await press(action("new-agent"));
    type("agent-name", "First");
    type("agent-instructions", "Answer.");
    await press(button("Create agent", dialog()));
    await press(button("Cancel", dialog()));
    await press(action("new-agent"));
    expect(field("agent-name").value).toBe("");
    type("agent-name", "Second");
    await api.land("first", CREATE);
    expect(push).not.toHaveBeenCalled();
    expect(field("agent-name").value).toBe("Second");
  });

  it("does not lead to the knowledge base it made", async () => {
    const CREATE = "POST /api/v1/knowledge/bases";
    api.routes[CREATE] = () => BASE;
    api.hold(CREATE);
    await show(<KnowledgeHome />);
    await press(action("new-base"));
    type("base-name", "First");
    await press(within(dialog()).getByRole("button", { name: /create/i }));
    await press(button("Cancel", dialog()));
    await press(action("new-base"));
    type("base-name", "Second");
    await api.land("first", CREATE);
    expect(push).not.toHaveBeenCalled();
    expect(field("base-name").value).toBe("Second");
  });

  it("does not lead to the lead it made", async () => {
    const CREATE = "POST /api/v1/leads";
    api.routes[CREATE] = () => LEAD;
    api.hold(CREATE);
    await show(<LeadsList />);
    await press(document.querySelector("[data-new-lead]")!);
    fireEvent.change(within(dialog()).getByRole("textbox", { name: /^Name/ }), {
      target: { value: "Mona" },
    });
    fireEvent.submit(document.querySelector("[data-lead-create]")!);
    await settle();
    expect(api.sent(CREATE)).toBe(1);
    await press(button("Close", dialog()));
    await api.land("first", CREATE);
    expect(push).not.toHaveBeenCalled();
  });

  it("leaves the text written since where it is", async () => {
    const ADD = "POST /api/v1/knowledge/bases/{knowledge_base_id}/documents";
    api.routes["GET /api/v1/knowledge/limits"] = () => ({
      sources: [{ source: "text", extensions: [".txt"], max_bytes: 1000 }],
      max_characters: 1000,
      max_title_length: 200,
    });
    api.routes[ADD] = () => ({ document: { id: ID } });
    api.hold(ADD);
    await show(<BaseDetail id={ID} />);
    await press(action("add-text"));
    type("text-title", "First");
    type("text-content", "One.");
    fireEvent.submit(dialog().querySelector("form")!);
    await settle();
    expect(api.sent(ADD)).toBe(1);
    await press(button("Cancel", dialog()));
    await press(action("add-text"));
    type("text-title", "Second");
    await api.land("first", ADD);
    expect(field("text-title").value).toBe("Second");
  });

  it("leaves the channel's new token where it is typed", async () => {
    const VERIFY = "POST /api/v1/whatsapp/accounts/{account_id}/verify";
    api.routes[VERIFY] = () => ({ id: ID });
    api.hold(VERIFY);
    await show(
      <UiProvider dir="ltr" locale="en">
        <ConnectionDetail id={ID} />
      </UiProvider>,
    );
    const openIt = () => press(button(/check|verify/i));
    const token = () => dialog().querySelector<HTMLInputElement>("[data-secret]")!;
    await openIt();
    fireEvent.change(token(), { target: { value: "first-token" } });
    await press(within(dialog()).getByRole("button", { name: /check|verify/i }));
    expect(api.sent(VERIFY)).toBe(1);
    await press(button("Cancel", dialog()));
    await openIt();
    fireEvent.change(token(), { target: { value: "second-token" } });
    await api.land("first", VERIFY);
    expect(token().value).toBe("second-token");
  });

  it("does not lead to the channel from another page", async () => {
    const CONNECT = "POST /api/v1/whatsapp/accounts";
    api.routes["GET /api/v1/billing/channel-capacity"] = () => ({
      remaining: 1,
      breakdown: { allowed_channel_types: ["whatsapp"] },
    });
    api.routes[CONNECT] = () => ({ id: ID });
    api.hold(CONNECT);
    const shown = await show(<ConnectAdapterPage adapterKey="whatsapp" />);
    const inputs = [...document.querySelectorAll<HTMLInputElement>("form input")];
    for (const input of inputs) fireEvent.change(input, { target: { value: "123456" } });
    fireEvent.submit(document.querySelector("form")!);
    await settle();
    expect(api.sent(CONNECT)).toBe(1);
    shown.unmount();
    await api.land("first", CONNECT);
    expect(push).not.toHaveBeenCalled();
  });

  it("does not lead to the channels from another page once the number is released", async () => {
    const RELEASE = "POST /api/v1/whatsapp/accounts/{account_id}/release";
    api.routes[RELEASE] = () => ({ id: ID });
    for (const left of [true, false]) {
      api.hold(RELEASE);
      const shown = await show(
        <UiProvider dir="ltr" locale="en">
          <ConnectionDetail id={ID} />
        </UiProvider>,
      );
      await press(button(/release/i));
      fireEvent.change(within(dialog()).getByRole("textbox"), { target: { value: "0000" } });
      await press(within(dialog()).getByRole("button", { name: /release/i }));
      if (left) shown.unmount();
      await api.land("first", RELEASE);
      expect(push).toHaveBeenCalledTimes(left ? 0 : 1);
    }
  });

  it("leads to the channel that took the plan's last place, though its form is gone", async () => {
    let remaining = 1;
    api.routes["GET /api/v1/billing/channel-capacity"] = () => ({
      remaining,
      breakdown: { allowed_channel_types: ["whatsapp"] },
    });
    api.routes["POST /api/v1/whatsapp/accounts"] = () => {
      remaining = 0;
      return { id: ID };
    };
    await show(<ConnectAdapterPage adapterKey="whatsapp" />);
    const inputs = [...document.querySelectorAll<HTMLInputElement>("form input")];
    for (const input of inputs) fireEvent.change(input, { target: { value: "123456" } });
    fireEvent.submit(document.querySelector("form")!);
    await settle();
    expect(document.querySelector("form")).toBeNull();
    expect(push).toHaveBeenCalledWith(`/channels/${ID}`);
  });
});

it("marking a conversation unread closes that one only, not the one opened since", async () => {
  const MARK = "POST /api/v1/conversations/{conversation_id}/unread";
  const { stored } = new ConversationDouble(api);
  const other = { ...stored, id: "44444444-4444-4444-8444-444444444444" };
  api.routes["GET /api/v1/conversations"] = () => ({ items: [stored], next_cursor: null });
  api.routes["GET /api/v1/conversations/unread-summary"] = () => ({
    unread_messages: 0,
    unread_conversations: 0,
  });
  api.routes[MARK] = () => stored;
  api.hold(MARK);
  address.id = stored.id;
  const shown = await show(<InboxScreen />);
  const mark = async () => {
    fireEvent(
      screen.getByRole("button", { name: /^(?!.*Assign).*Test Customer/ }),
      new MouseEvent("pointerdown", { bubbles: true, button: 0 }),
    );
    fireEvent.click(await screen.findByRole("menuitem", { name: "Mark as unread" }));
    await settle();
  };
  await mark();
  address.id = other.id;
  shown.rerender(<InboxScreen />);
  await settle();
  await api.land("first", MARK);
  expect(push).not.toHaveBeenCalled();

  address.id = stored.id;
  shown.rerender(<InboxScreen />);
  await settle();
  await mark();
  await api.land("first", MARK);
  expect(push).toHaveBeenCalledWith("/inbox");
});

describe("a file sent to a customer", () => {
  const SEND = "POST /api/v1/conversations/{conversation_id}/messages/media";
  const attach = (bytes: number) => {
    const picture = new File([new Uint8Array(bytes)], "price.png", { type: "image/png" });
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [picture] },
    });
    return picture;
  };
  const write = (value: string) =>
    fireEvent.change(document.querySelector("[data-composer-field]")!, { target: { value } });
  const send = () => press(document.querySelector("[data-send]")!);

  it("is tried again after another conversation was looked at", async () => {
    const double = new ConversationDouble(api);
    const bodies: FormData[] = [];
    api.routes[SEND] = ({ body }) => {
      bodies.push(body as unknown as FormData);
      return bodies.length === 1 ? new Refusal(503, "x") : double.arrive("The price");
    };
    const shown = await show(<OpenConversation />);
    const picture = attach(20_480);
    await settle();
    expect(document.body.textContent).toContain("20 KB");
    write("The price");
    await send();
    expect(api.sent(SEND)).toBe(1);

    shown.rerender(<OpenConversation look="away" />);
    await settle();
    shown.rerender(<OpenConversation />);
    await settle();
    await press(document.querySelector("[data-retry]")!);
    expect(bodies).toHaveLength(2);
    expect(bodies[1]!.get("file")).toEqual(picture);
    expect(bodies[1]!.get("caption")).toBe("The price");
    expect(document.querySelector("[data-retry]")).toBeNull();
  });

  it("takes no longer a caption than the API does", async () => {
    new ConversationDouble(api);
    await show(<OpenConversation />);
    write("a".repeat(1025));
    await settle();
    expect(document.body.textContent).not.toContain("at most");
    attach(10);
    await settle();
    expect(document.body.textContent).toContain("at most 1024 characters");
    fireEvent.keyDown(document.querySelector("[data-composer-field]")!, { key: "Enter" });
    await settle();
    expect(api.sent(SEND)).toBe(0);
  });
});

describe("an answer about one row", () => {
  const invitation = (id: string, email: string) => ({
    id,
    email,
    role: "member",
    status: "pending",
    locale: "en",
    expires_at: "2099-01-01T00:00:00Z",
    created_at: "2026-11-01T10:00:00Z",
    invited_by: null,
  });

  it("keeps the next address being typed while the first invitation is sent", async () => {
    const INVITE = "POST /api/v1/invitations";
    api.routes[INVITE] = () => invitation(ID, "first@example.test");
    api.hold(INVITE);
    await show(<InvitationsPage />);
    type("invite-email", "first@example.test");
    await press(action("invite"));
    type("invite-email", "second@example.test");
    await api.land("first", INVITE);
    expect(field("invite-email").value).toBe("second@example.test");
  });

  it("does not close the question about another invitation", async () => {
    const REVOKE = "DELETE /api/v1/invitations/{invitation_id}";
    api.routes["GET /api/v1/invitations"] = () => [
      invitation("a", "a@example.test"),
      invitation("b", "b@example.test"),
    ];
    api.routes[REVOKE] = () => ({});
    api.hold(REVOKE);
    await show(<InvitationsPage />);
    const rows = () => [...document.querySelectorAll('[data-action="revoke"]')];
    await press(rows()[0]!);
    await press(within(dialog()).getByRole("button", { name: /revoke/i }));
    await press(button("Cancel", dialog()));
    await press(rows()[1]!);
    await api.land("first", REVOKE);
    expect(dialog().textContent).toContain("b@example.test");
  });

  it("does not close the question about another card, and brings no old failure into it", async () => {
    const DEFAULT = "POST /api/v1/billing/payment-methods/{method_id}/default";
    const card = (id: string, is_default: boolean) => ({
      id,
      is_default,
      brand: "Visa",
      masked_pan: "xxxx-1234",
      created_at: "2026-11-01T10:00:00Z",
    });
    api.routes["GET /api/v1/billing/payment-methods"] = () => [card("a", true), card("b", false)];
    api.routes[DEFAULT] = () => card("b", true);
    api.hold(DEFAULT);
    await show(<PaymentMethodsPage />);
    await press(action("make-default"));
    await press(action("remove-card"));
    await api.land("first", DEFAULT);
    expect(dialog()).toBeTruthy();
    await press(button("Cancel", dialog()));

    api.free(DEFAULT);
    api.routes[DEFAULT] = () => new Refusal(503, "x");
    await press(action("make-default"));
    expect(screen.getByRole("alert")).toBeTruthy();
    await press(action("remove-card"));
    expect(within(dialog()).queryByRole("alert")).toBeNull();
  });
});

describe("a document's dates", () => {
  const zone = process.env["TZ"];
  afterEach(() => {
    if (zone === undefined) delete process.env["TZ"];
    else process.env["TZ"] = zone;
  });

  it("count from the start of the first day to the end of the last, where the person is", () => {
    process.env["TZ"] = "Africa/Cairo";
    expect(dayStart("2026-11-05")).toBe("2026-11-04T22:00:00.000Z");
    expect(dayEnd("2026-11-05")).toBe("2026-11-05T21:59:59.999Z");
  });
});
