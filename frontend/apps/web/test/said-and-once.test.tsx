// @vitest-environment jsdom
/**
 * Small things a person was left without: a refusal nobody said, a second press that sent a used
 * code or link again while the next page was on its way, a banner that outlived its reason, a
 * message announced and never shown.
 */
import type { QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AccountPage } from "../components/account/account-page";
import { AgentDetail } from "../components/ai/agent-detail";
import { AcceptInvitation } from "../components/auth/accept-invitation";
import { ResetForm } from "../components/auth/password-reset";
import { VerifyForm } from "../components/auth/verify-form";
import { InboxScreen } from "../components/inbox/inbox-screen";
import { BaseDetail } from "../components/knowledge/base-detail";
import { MembersPage } from "../components/team/members-page";
import { WorkspaceList } from "../components/workspace/workspaces";
import { catchUpWait, mayPass } from "../lib/inbox/live";
import { handleFrame } from "../lib/stream-handlers";
import { ConversationDouble, frame, OpenConversation, words } from "./conversation-double";
import { HeldApi, inApp, Refusal, settle } from "./held-api";
import {
  AGENT,
  BASE,
  button,
  clientInAHurry,
  ID,
  ownersWorkspace,
  page,
  routesFor,
  scope,
  signedIn,
} from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
const address = vi.hoisted(() => ({ search: new URLSearchParams() }));
vi.mock("next/navigation", () => {
  // The next page never draws: the moment between the answer and the page being left.
  const router = { replace: vi.fn(), push: vi.fn() };
  return {
    useRouter: () => router,
    usePathname: () => "/",
    useSearchParams: () => address.search,
    useParams: () => ({}),
  };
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
  vi.useRealTimers();
  address.search = new URLSearchParams();
  document.head.querySelector("[data-test-style]")?.remove();
  window.history.replaceState(null, "", "/");
});

async function open(one: ReactNode) {
  render(one, { wrapper: inApp(client) });
  await settle();
}
const dialog = () => screen.getByRole("dialog");
const submit = async () => {
  fireEvent.submit(document.querySelector("form")!);
  await settle();
};
const fill = (name: string, value: string) =>
  fireEvent.change(document.querySelector(`[name="${name}"]`)!, { target: { value } });

describe("a form that leads to another page is sent once", () => {
  it("the code that verifies an address", async () => {
    const SEND = "POST /api/v1/auth/email/verification/verify";
    api.routes[SEND] = () => ({});
    await open(<VerifyForm />);
    fill("code", "123456");
    await submit();
    await submit();
    expect(api.sent(SEND)).toBe(1);
  });

  it("a new password", async () => {
    const SEND = "POST /api/v1/auth/password-reset/confirm";
    window.history.replaceState(null, "", "/reset-password?token=abc");
    await open(<ResetForm />);
    fill("password", "a long enough one");
    fill("confirm", "a long enough one");
    // Refused: it can be sent again.
    api.routes[SEND] = () => new Refusal(422, "validation_error");
    await submit();
    api.routes[SEND] = () => ({});
    await submit();
    await submit();
    expect(api.sent(SEND)).toBe(2);
  });

  it("an invitation", async () => {
    const SEND = "POST /api/v1/invitations/accept";
    window.history.replaceState(null, "", "/invitations/accept?token=abc");
    context.session = {
      ...signedIn(api, { login: () => Promise.resolve() }),
      status: "signed-out",
    };
    api.routes[SEND] = () => ({ email: "x@example.test", workspace: { name: "W", slug: "w" } });
    await open(<AcceptInvitation />);
    fill("password", "a long enough one");
    await submit();
    await submit();
    expect(api.sent(SEND)).toBe(1);
  });
});

it("another workspace is entered once", async () => {
  const switchWorkspace = vi.fn(() => Promise.resolve());
  context.session = {
    ...signedIn(api, { switchWorkspace }),
    profile: { workspaces: [{ id: "w2", slug: "two", name: "Two", role: "member" }] },
    workspace: { slug: "one" },
  };
  await open(<WorkspaceList />);
  const enter = () => screen.getAllByRole<HTMLButtonElement>("button")[0]!;
  fireEvent.click(enter());
  await settle();
  fireEvent.click(enter());
  await settle();
  expect(switchWorkspace).toHaveBeenCalledTimes(1);
});

it("Escape closes a document's details even while the dialog above them fades; one press never closes both", async () => {
  const DOCUMENT = {
    id: ID,
    knowledge_base_id: ID,
    title: "Price list",
    source_type: "text",
    status: "ready",
    chunk_count: 1,
    created_at: BASE.created_at,
    updated_at: BASE.created_at,
  };
  const style = document.createElement("style");
  style.dataset["testStyle"] = "";
  style.textContent = '[data-state="closed"] { animation-name: closing; }';
  document.head.append(style);
  address.search = new URLSearchParams({ doc: ID });
  api.routes["GET /api/v1/knowledge/documents"] = () => page([DOCUMENT]);
  api.routes["GET /api/v1/knowledge/documents/{document_id}"] = () => DOCUMENT;
  await open(<BaseDetail id={ID} />);
  const replace = vi.spyOn(useRouter(), "replace").mockClear();
  fireEvent.click(document.querySelector('[data-action="delete-document"]')!);
  await settle();
  const escape = () => fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  escape();
  await settle();
  expect(screen.getByRole("dialog").dataset["state"]).toBe("closed");
  expect(replace).not.toHaveBeenCalled();
  escape();
  await settle();
  expect(replace).toHaveBeenCalledTimes(1);
});

describe("a refusal is said", () => {
  const DELETE = "DELETE /api/v1/knowledge/bases/{knowledge_base_id}";

  it("a knowledge base whose documents could not all be deleted; the next attempt starts clean", async () => {
    api.routes["GET /api/v1/knowledge/bases/{knowledge_base_id}"] = () => BASE;
    api.routes[DELETE] = ({ query }) =>
      query["cascade"]
        ? new Refusal(409, "knowledge_base_delete_incomplete")
        : new Refusal(409, "knowledge_base_not_empty");
    await open(<BaseDetail id={ID} />);
    fireEvent.click(button("Delete knowledge base"));
    await settle();
    fireEvent.click(button("Delete", screen.getByRole("dialog")));
    await settle();
    expect(within(dialog()).queryByRole("alert")).toBeNull();
    fireEvent.change(within(dialog()).getByRole("textbox"), { target: { value: BASE.name } });
    fireEvent.click(button("Delete", dialog()));
    await settle();
    expect(within(dialog()).getByRole("alert").textContent).toBeTruthy();
    fireEvent.click(button("Cancel", dialog()));
    await settle();
    fireEvent.click(button("Delete knowledge base"));
    await settle();
    expect(within(dialog()).queryByRole("alert")).toBeNull();
  });

  it('"mark as unread", from the list', async () => {
    const stored = new ConversationDouble(api).stored;
    api.routes["GET /api/v1/conversations"] = () => page([stored]);
    api.routes["GET /api/v1/conversations/unread-summary"] = () => ({
      unread_messages: 0,
      unread_conversations: 0,
    });
    api.routes["POST /api/v1/conversations/{conversation_id}/unread"] = () => new Refusal(503, "x");
    await open(<InboxScreen />);
    fireEvent(
      screen.getByRole("button", { name: /Test Customer/ }),
      new MouseEvent("pointerdown", { bubbles: true, button: 0 }),
    );
    fireEvent.click(await screen.findByRole("menuitem"));
    await settle();
    expect(document.querySelector("[data-list-problem]")?.textContent).toBeTruthy();
  });

  it("of the person it was about, and not of the next one", async () => {
    const people = ["Mona", "Karim"].map((name, index) => ({
      id: `p${index}`,
      user_id: `user-${index}`,
      full_name: name,
      email: `person-${index}@example.test`,
      role: "member",
      status: "active",
      joined_at: "2026-11-01T10:00:00Z",
    }));
    api.routes["GET /api/v1/workspace/members"] = () => ({ members: people });
    api.routes["DELETE /api/v1/workspace/members/{user_id}"] = () => new Refusal(503, "x");
    await open(<MembersPage />);
    fireEvent.click(button(/Remove Mona/));
    await settle();
    fireEvent.click(button("Remove", dialog()));
    await settle();
    expect(within(dialog()).getByRole("alert").textContent).toBeTruthy();
    fireEvent.click(button("Cancel", dialog()));
    await settle();
    fireEvent.click(button(/Remove Karim/));
    await settle();
    expect(within(dialog()).queryByRole("alert")).toBeNull();
  });

  it("the workspace that could not be opened to hand it over", async () => {
    api.routes["DELETE /api/v1/auth/me"] = () =>
      new Refusal(409, "account_owns_workspaces", {
        workspaces: [{ id: ID, name: "Test Workspace", slug: "test-ws" }],
      });
    context.session = {
      ...signedIn(api, { switchWorkspace: () => Promise.reject(new TypeError("offline")) }),
      profile: { ...signedIn(api).profile, has_password: true, google_connected: false },
    };
    context.workspace = {
      ...ownersWorkspace,
      leaveWorkspace: () => undefined,
      rejoinWorkspace: () => undefined,
    };
    await open(<AccountPage />);
    fireEvent.click(document.querySelector('[data-action="close-account"]')!);
    await settle();
    const password = () =>
      document.querySelector<HTMLInputElement>('[data-field="close-password"]')!;
    fireEvent.change(password(), { target: { value: "a-password" } });
    fireEvent.click(button("Cancel", dialog()));
    await settle();
    fireEvent.click(document.querySelector('[data-action="close-account"]')!);
    await settle();
    // Cancelled: what was typed is gone, as when the dialog is closed with its cross.
    expect(password().value).toBe("");
    fireEvent.change(password(), { target: { value: "a-password" } });
    fireEvent.submit(password().closest("form")!);
    await settle();
    fireEvent.click(button("Cancel", dialog()));
    await settle();
    fireEvent.click(document.querySelector('[data-action="hand-over"]')!);
    await settle();
    expect(document.querySelector("[data-hand-over-error]")?.textContent).toBeTruthy();
  });
});

it("the agent is read again when a tool is switched: its banner hangs on it", async () => {
  const READ = "GET /api/v1/agents/{agent_id}";
  let unreachable = true;
  api.routes[READ] = () => ({ ...AGENT, knowledge_unreachable: unreachable });
  api.routes["PUT /api/v1/agents/{agent_id}/tools"] = ({ body }) => {
    unreachable = false;
    return { ...body, config: null };
  };
  await open(<AgentDetail id={ID} />);
  const asked = api.sent(READ);
  fireEvent.click(screen.getAllByRole("switch")[0]!);
  await settle();
  expect(api.sent(READ)).toBeGreaterThan(asked);
});

describe("a message announced while the connection is bad", () => {
  const { messages } = ConversationDouble.requests;
  const later = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  it("is shown once the connection is back, without another message", async () => {
    const double = new ConversationDouble(api);
    await open(<OpenConversation />);
    const stored = api.routes[messages]!;
    double.arrive("Are you there?");
    api.routes[messages] = () => new Refusal(503, "x");
    vi.useFakeTimers();
    handleFrame(frame("message.created", { message_id: "m5" }), { queryClient: client, scope });
    await later(1_500);
    expect(words()).not.toContain("Are you there?");
    await later(3_000);
    api.routes[messages] = stored;
    await later(10_000);
    expect(words()).toContain("Are you there?");
    const asked = api.sent(messages);
    await later(60_000);
    expect(api.sent(messages)).toBe(asked);
  });

  it("is asked for later each time, and not at all after a refusal", () => {
    expect([1, 2, 3, 9].map(catchUpWait)).toEqual([2_000, 4_000, 8_000, 30_000]);
    expect([null, 0, 503, 429].map(mayPass)).toEqual([true, true, true, true]);
    expect([401, 403, 404].map(mayPass)).toEqual([false, false, false]);
  });
});
