// @vitest-environment jsdom
/**
 * A refresh in the background that does not get through changes nothing on the screen. It used to
 * put "could not be loaded" where the page was, with whatever the person had typed there. A record
 * that is gone, or a page that never loaded, is still said.
 */
import type { QueryClient } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentDetail } from "../components/ai/agent-detail";
import { AgentsList } from "../components/ai/agents-list";
import { ConnectionDetail } from "../components/app/channels/connection-detail";
import { LeadBoard } from "../components/app/home-panels";
import { InvoicesPage } from "../components/billing/invoices";
import { ContactsList } from "../components/customers/contacts-list";
import { LeadDetail } from "../components/customers/lead-detail";
import { LeadsList } from "../components/customers/leads-list";
import { ConversationListPane } from "../components/inbox/conversation-list-pane";
import { InboxRuntimeProvider } from "../components/inbox/inbox-runtime";
import { BaseDetail } from "../components/knowledge/base-detail";
import { KnowledgeHome } from "../components/knowledge/knowledge-home";
import { ActivityLog } from "../components/settings/activity-log";
import { WorkspaceSettings } from "../components/settings/workspace-settings";
import { InvitationsPage } from "../components/team/invitations-page";
import { MembersPage } from "../components/team/members-page";
import { bubbles, ConversationDouble, OpenConversation } from "./conversation-double";
import { HeldApi, inApp, Refusal, settle } from "./held-api";
import {
  button,
  clientInAHurry,
  field,
  ID,
  ownersWorkspace,
  page,
  readsFail,
  routesFor,
  signedIn,
  type,
} from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: vi.fn() };
  const search = new URLSearchParams();
  return { useRouter: () => router, usePathname: () => "/", useSearchParams: () => search };
});

beforeEach(() => {
  api = new HeldApi();
  client = clientInAHurry();
  context.session = signedIn(api);
  context.workspace = ownersWorkspace;
  routesFor(api);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function open(one: ReactNode) {
  render(one, { wrapper: inApp(client) });
  await settle();
}
async function refresh() {
  void client.invalidateQueries();
  await settle();
}
/** What the page says, without what is only read out. */
const shown = () => document.body.textContent ?? "";

const SCREENS: Array<[string, ReactNode]> = [
  ["the agents", <AgentsList key="1" />],
  ["an agent", <AgentDetail key="2" id={ID} />],
  ["a lead", <LeadDetail key="3" id={ID} />],
  ["the leads", <LeadsList key="4" />],
  ["the customers", <ContactsList key="5" />],
  ["the board on Home", <LeadBoard key="6" />],
  ["a knowledge base", <BaseDetail key="7" id={ID} />],
  ["the knowledge page", <KnowledgeHome key="8" />],
  ["the workspace's settings", <WorkspaceSettings key="9" />],
  ["the team", <MembersPage key="10" />],
  ["the invitations", <InvitationsPage key="11" />],
  ["a channel", <ConnectionDetail key="14" id={ID} />],
  ["the activity", <ActivityLog key="12" />],
  ["the invoices", <InvoicesPage key="13" />],
];

describe("a background refresh that fails", () => {
  it.each(SCREENS)("leaves %s as it was", async (_name, one) => {
    await open(one);
    const before = shown();
    const asked = api.calls.length;
    readsFail(api);
    await refresh();
    expect(api.calls.length).toBeGreaterThan(asked);
    expect(shown()).toBe(before);
  });

  it("leaves the open conversation as it was", async () => {
    new ConversationDouble(api);
    await open(<OpenConversation />);
    expect(bubbles()).toHaveLength(2);
    readsFail(api);
    await refresh();
    expect(bubbles()).toHaveLength(2);
  });

  it("keeps what was being typed", async () => {
    await open(<AgentDetail id={ID} />);
    type("name", "Half a na");
    readsFail(api);
    await refresh();
    expect(field("name").value).toBe("Half a na");
  });
});

describe("what still takes the page's place", () => {
  it.each(SCREENS)("%s that never loaded", async (_name, one) => {
    readsFail(api);
    await open(one);
    expect(screen.getAllByRole("button", { name: /try again|retry/i }).length).toBeGreaterThan(0);
  });

  it("a record that is gone", async () => {
    await open(<LeadDetail id={ID} />);
    readsFail(api, 404);
    await refresh();
    expect(screen.queryByText("Test Lead")).toBeNull();
  });

  it("an open conversation that never loaded can be asked for again", async () => {
    new ConversationDouble(api);
    readsFail(api);
    await open(<OpenConversation />);
    new ConversationDouble(api);
    button("Try again").click();
    await settle();
    expect(bubbles()).toHaveLength(2);
  });
});

describe("the next page that does not come", () => {
  const CONTACTS = "GET /api/v1/contacts";

  it("is said by the button, and the rows stay", async () => {
    await open(<ContactsList />);
    const first = api.routes[CONTACTS]!;
    api.routes[CONTACTS] = () => new Refusal(503, "x");
    button("Load more").click();
    await settle();
    expect(screen.getByText("Test Customer")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("could not be loaded");
    api.routes[CONTACTS] = first;
    button("Load more").click();
    await settle();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getAllByText("Test Customer")).toHaveLength(2);
  });

  it("is not asked for over and over by being in view (the inbox)", async () => {
    // Everything observed is in view at once.
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(private readonly seen: (entries: unknown[]) => void) {}
        observe() {
          setTimeout(() => this.seen([{ isIntersecting: true }]), 0);
        }
        disconnect() {}
      },
    );
    const LIST = "GET /api/v1/conversations";
    const stored = new ConversationDouble(api).stored;
    api.routes["GET /api/v1/conversations/unread-summary"] = () => ({
      unread_messages: 0,
      unread_conversations: 0,
    });
    api.routes[LIST] = ({ query }) =>
      query["cursor"] ? new Refusal(503, "x") : page([stored], "c1");
    await open(
      <InboxRuntimeProvider>
        <ConversationListPane
          view={{ status: null, assignedTo: null, mode: null, priority: null, unread: false }}
          openId={null}
          onMarkUnread={() => undefined}
        />
      </InboxRuntimeProvider>,
    );
    const asked = api.sent(LIST);
    await settle();
    await settle();
    expect(api.sent(LIST)).toBe(asked);
    expect(document.querySelector("[data-more-failed]")).not.toBeNull();
    expect(document.querySelectorAll("[data-conversation-row]")).toHaveLength(1);
  });
});
