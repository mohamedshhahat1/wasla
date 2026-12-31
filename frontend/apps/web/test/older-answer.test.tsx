// @vitest-environment jsdom
/**
 * An answer the API gave earlier never replaces a later one. Two requests for one record can be on
 * their way together - a save and the read that coming back to the tab sends, two saves of two
 * sections - and the network may deliver them in either order. What the person sees at the end is
 * what is stored.
 *
 * The API is a double that answers from what is stored when a request is sent; the test lands the
 * answers, here always the ones asked for last first. The screens and the query client are real.
 */
import { QueryClient, type QueryKey } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentDetail } from "../components/ai/agent-detail";
import { ReturnPage } from "../components/billing/return-page";
import { LeadDetail } from "../components/customers/lead-detail";
import type { LeadRead } from "../components/customers/shared";
import { BaseDetail } from "../components/knowledge/base-detail";
import { KnowledgeHome } from "../components/knowledge/knowledge-home";
import { WorkspaceSettings } from "../components/settings/workspace-settings";
import { agentKey } from "../lib/ai/keys";
import { conversationKey, leadKey } from "../lib/inbox/keys";
import { baseKey, settingsKey } from "../lib/knowledge/keys";
import { workspaceKey } from "../lib/team/keys";
import { ConversationDouble, OpenConversation } from "./conversation-double";
import { HeldApi, inApp, Refusal, settle } from "./held-api";

const ME = "11111111-1111-4111-8111-111111111111";
const ID = ConversationDouble.id;
const scope = { workspaceId: "ws", sessionGeneration: 1 };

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
  client = new QueryClient();
  context.session = {
    status: "signed-in",
    profile: { id: ME, full_name: "Test Owner", email: "owner@example.test" },
    profileLoaded: true,
    reloadProfile: () => Promise.resolve(null),
    session: { api: api.client },
  };
  context.workspace = {
    workspaceId: "ws",
    scope,
    role: "tenant_owner",
    liveState: { kind: "open" },
    recheck: () => Promise.resolve(),
  };
  api.routes["GET /api/v1/workspace/members"] = () => ({ members: [] });
});

afterEach(() => cleanup());

const field = (name: string) => document.querySelector<HTMLInputElement>(`[data-field="${name}"]`)!;
const type = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });
const press = (name: string | RegExp, inside: HTMLElement = document.body) =>
  fireEvent.click(within(inside).getByRole("button", { name }));
const heading = () => screen.getByRole("heading", { level: 1 }).textContent;
const page = (items: unknown[], next: string | null = null) => ({ items, next_cursor: next });

/** Something else asks for this record again: coming back to the tab, a live update. */
const readAgain = (key: QueryKey) => void client.invalidateQueries({ queryKey: key });

async function openMenu(trigger: Element): Promise<HTMLElement[]> {
  // Radix opens its menu on a primary pointer-down; jsdom has no PointerEvent of its own.
  fireEvent(trigger, new MouseEvent("pointerdown", { bubbles: true, button: 0 }));
  return screen.findAllByRole("menuitem");
}

describe("a lead", () => {
  const READ = "GET /api/v1/leads/{lead_id}";
  const SAVE = "PATCH /api/v1/leads/{lead_id}";
  const MOVE = "POST /api/v1/leads/{lead_id}/status";
  let stored: LeadRead;

  beforeEach(async () => {
    stored = {
      id: ID,
      contact_id: null,
      conversation_id: null,
      name: "Before",
      phone: null,
      email: null,
      interest: null,
      budget_amount: null,
      budget_currency: null,
      status: "new",
      next_statuses: ["contacted", "lost"],
      source: "manual",
      score: 10,
      assigned_to_id: null,
      tags: [],
      custom_fields: {},
      human_verified_fields: [],
      qualified_at: null,
      closed_at: null,
      last_activity_at: null,
      created_at: "2026-11-01T10:00:00Z",
      updated_at: "2026-11-01T10:00:00Z",
    };
    api.routes[READ] = () => stored;
    api.routes[SAVE] = ({ body }) => (stored = { ...stored, ...body });
    api.routes[MOVE] = () =>
      (stored = { ...stored, status: "contacted", next_statuses: ["qualified", "lost"] });
    api.routes["GET /api/v1/leads/{lead_id}/notes"] = () => page([]);
    api.routes["GET /api/v1/leads/{lead_id}/activity"] = () => page([]);
    render(<LeadDetail id={ID} />, { wrapper: inApp(client) });
    await settle();
  });

  const saveSection = (name: string) =>
    press("Save", document.querySelector<HTMLElement>(`[data-section="${name}"]`)!);
  const status = () =>
    document.querySelector("[data-lead-status]")!.getAttribute("data-lead-status");

  it("keeps the name just saved, though the page was being read again", async () => {
    type("name", "After");
    api.hold(READ, SAVE);
    readAgain(leadKey(scope, ID));
    saveSection("name");
    await settle();
    await api.landLatestFirst();
    expect(stored.name).toBe("After");
    expect(heading()).toBe("After");
  });

  it("keeps a status just moved, though the page was being read again", async () => {
    api.hold(READ, MOVE);
    readAgain(leadKey(scope, ID));
    fireEvent.click((await openMenu(screen.getByRole("button", { name: /change/i })))[0]!);
    await settle();
    await api.landLatestFirst();
    expect(status()).toBe("contacted");
  });

  it("keeps both of two sections saved one after the other", async () => {
    type("name", "After");
    type("interest", "A flat");
    api.hold(SAVE);
    saveSection("name");
    await settle();
    saveSection("interest");
    await settle();
    await api.landLatestFirst();
    expect(stored).toMatchObject({ name: "After", interest: "A flat" });
    expect(heading()).toBe("After");
    expect(field("interest").value).toBe("A flat");
  });

  it("keeps a move and a section saved right after it", async () => {
    type("name", "After");
    api.hold(SAVE, MOVE);
    fireEvent.click((await openMenu(screen.getByRole("button", { name: /change/i })))[0]!);
    await settle();
    saveSection("name");
    await settle();
    await api.landLatestFirst();
    expect(status()).toBe("contacted");
    expect(heading()).toBe("After");
  });

  it("a move that waited for a save still names the status the person saw", async () => {
    const moves: unknown[] = [];
    api.routes[MOVE] = ({ body }) => {
      moves.push(body);
      return stored;
    };
    type("name", "After");
    api.hold(SAVE);
    saveSection("name");
    await settle();
    fireEvent.click((await openMenu(screen.getByRole("button", { name: /change/i })))[0]!);
    await settle();
    // Meanwhile a colleague moved it: the save's answer shows that, the move must not hide it.
    stored = { ...stored, status: "qualified", next_statuses: ["proposal", "lost"] };
    api.routes[SAVE] = () => stored;
    await api.landLatestFirst();
    expect(moves).toEqual([{ status: "contacted", expected_status: "new" }]);
  });
});

describe("the open conversation", () => {
  const { read: READ, mode: MODE, close: CLOSE } = ConversationDouble.requests;
  let conversation: ConversationDouble;

  beforeEach(async () => {
    conversation = new ConversationDouble(api);
    render(<OpenConversation />, { wrapper: inApp(client) });
    await settle();
  });

  it("stays taken over, though it was being read again", async () => {
    api.hold(READ, MODE);
    readAgain(conversationKey(scope, ID));
    press("Take over");
    await settle();
    await api.landLatestFirst();
    expect(conversation.stored.mode).toBe("human");
    expect(screen.getByRole("button", { name: "Hand back to AI" })).toBeTruthy();
  });

  it("stays closed, though the take-over pressed before it answers last", async () => {
    api.hold(MODE, CLOSE);
    press("Take over");
    await settle();
    const items = await openMenu(document.querySelector("[data-conversation-menu]")!);
    fireEvent.click(items.find((item) => item.textContent === "Close")!);
    await settle();
    await api.landLatestFirst();
    expect(conversation.stored).toMatchObject({ mode: "human", status: "closed" });
    expect(screen.getByRole("button", { name: "Hand back to AI" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reopen" })).toBeTruthy();
  });

  it("names who has it now after a refused assignment, though it was being read again", async () => {
    const { assign: ASSIGN } = ConversationDouble.requests;
    api.routes[ASSIGN] = () => new Refusal(409, "stale_assignment");
    api.hold(READ);
    readAgain(conversationKey(scope, ID));
    await settle();
    // A colleague takes it after that read was answered and before this press.
    conversation.stored = {
      ...conversation.stored,
      assigned_to_id: ConversationDouble.colleague.user_id,
    };
    const [mine] = await openMenu(document.querySelector("[data-assign]")!);
    fireEvent.click(mine!);
    await settle();
    await api.landLatestFirst();
    expect(document.querySelector("[data-action-notice]")!.textContent).toContain("Test Colleague");
  });
});

describe("an AI agent", () => {
  const READ = "GET /api/v1/agents/{agent_id}";
  const SAVE = "PATCH /api/v1/agents/{agent_id}";
  const TOOLS = "GET /api/v1/agents/{agent_id}/tools";
  const GRANT = "PUT /api/v1/agents/{agent_id}/tools";
  let stored: Record<string, unknown>;
  let grants: Array<Record<string, unknown>>;

  beforeEach(async () => {
    stored = {
      id: ID,
      name: "Before",
      description: null,
      status: "active",
      model: "model-a",
      system_prompt: "You answer questions about the test company.",
      temperature: 0.3,
      max_output_tokens: 2048,
      memory_message_limit: 20,
      memory_token_budget: 4000,
      is_default: false,
      escalation_sentiment: "angry",
      created_at: "2026-11-01T10:00:00Z",
      updated_at: "2026-11-01T10:00:00Z",
      knowledge_unreachable: false,
    };
    grants = [];
    let saves = 0;
    api.routes[READ] = () => stored;
    api.routes[SAVE] = ({ body }) => {
      saves += 1;
      stored = { ...stored, ...body, updated_at: `2026-11-01T10:0${saves}:00Z` };
      return stored;
    };
    api.routes["GET /api/v1/agents/options"] = () => ({
      models: ["model-a"],
      default_model: "model-a",
      max_output_tokens: { default: 2048, ceiling: 2048 },
      bounds: {
        name: { max_length: 200 },
        description: { max_length: 500 },
        system_prompt: { max_length: 20000 },
        temperature: { min: 0, max: 2 },
        memory_message_limit: { min: 1, max: 200 },
        memory_token_budget: { min: 200, max: 100000 },
      },
      default_knowledge_grant: true,
    });
    api.routes["GET /api/v1/agents/available-tools"] = () => [
      { name: "record_lead_details", description: "x", parameters: {} },
      { name: "schedule_follow_up", description: "x", parameters: {} },
    ];
    api.routes[TOOLS] = () => grants;
    api.routes[GRANT] = ({ body }) => {
      const grant = { ...body, config: null };
      grants = [...grants, grant];
      return grant;
    };
    render(<AgentDetail id={ID} />, { wrapper: inApp(client) });
    await settle();
  });

  const save = () => fireEvent.click(document.querySelector('[data-action="save-agent"]')!);

  it("keeps the name just saved, though the page was being read again", async () => {
    type("name", "After");
    api.hold(READ, SAVE);
    readAgain(agentKey(scope, ID));
    save();
    await settle();
    await api.landLatestFirst();
    expect(stored["name"]).toBe("After");
    expect(heading()).toBe("After");
  });

  it("stays disabled, though the form saved before it answers last", async () => {
    type("name", "After");
    api.hold(SAVE);
    save();
    await settle();
    press("Disable");
    await settle();
    await api.landLatestFirst();
    expect(stored).toMatchObject({ name: "After", status: "disabled" });
    expect(heading()).toBe("After");
    expect(document.querySelector("[data-agent-status]")!.getAttribute("data-agent-status")).toBe(
      "disabled",
    );
  });

  it("sends the form as it was when Save was pressed, though another change goes first", async () => {
    api.hold(SAVE, READ);
    press("Disable");
    await settle();
    type("name", "After");
    save();
    await settle();
    await api.landLatestFirst();
    expect(stored).toMatchObject({ name: "After", status: "disabled" });
    expect(heading()).toBe("After");
  });

  it("each tool stays busy until its own change is shown", async () => {
    const [first, second] = screen.getAllByRole<HTMLButtonElement>("switch");
    const state = () =>
      screen
        .getAllByRole<HTMLButtonElement>("switch")
        .map(
          (one) =>
            `${one.getAttribute("aria-checked") === "true" ? "on" : "off"}${one.disabled ? ", busy" : ""}`,
        );
    api.hold(GRANT, TOOLS);
    fireEvent.click(first!);
    await settle();
    fireEvent.click(second!);
    await settle();
    // Pressed again, the first would send its change twice.
    expect(state()).toEqual(["off, busy", "off, busy"]);
    await api.land("first", GRANT);
    // Saved but not yet read again: still not something to press.
    expect(state()).toEqual(["off, busy", "off, busy"]);
    await api.landLatestFirst();
    expect(state()).toEqual(["on", "on"]);
    expect(api.sent(GRANT)).toBe(2);
  });
});

describe("the knowledge pages", () => {
  const SETTINGS = "GET /api/v1/knowledge/settings";
  const CHANGE = "PATCH /api/v1/knowledge/settings";
  const BASE = "GET /api/v1/knowledge/bases/{knowledge_base_id}";
  const RENAME = "PATCH /api/v1/knowledge/bases/{knowledge_base_id}";
  let base: Record<string, unknown>;

  beforeEach(() => {
    base = {
      id: ID,
      name: "Before",
      description: "Old words",
      created_at: "2026-11-01T10:00:00Z",
    };
    api.routes["GET /api/v1/knowledge/bases"] = () => [];
    api.routes["GET /api/v1/knowledge/documents"] = () => page([]);
    api.routes[BASE] = () => base;
    api.routes[RENAME] = ({ body }) => (base = { ...base, ...body });
  });

  it("an answer setting just switched stays switched, though it was being read again", async () => {
    let on = false;
    const answer = () => ({ overrides: on ? { hybrid: true } : {}, effective: { hybrid: on } });
    api.routes[SETTINGS] = answer;
    api.routes[CHANGE] = ({ body }) => {
      on = Boolean(body["hybrid"]);
      return answer();
    };
    render(<KnowledgeHome />, { wrapper: inApp(client) });
    await settle();
    press("Answer settings");
    await settle();
    const hybrid = () => screen.getByRole("switch", { name: "Match exact words too" });
    api.hold(SETTINGS, CHANGE);
    readAgain(settingsKey(scope));
    fireEvent.click(hybrid());
    await settle();
    await api.landLatestFirst();
    expect(on).toBe(true);
    expect(hybrid().getAttribute("aria-checked")).toBe("true");
  });

  const edit = async (open: string, label: string, value: string) => {
    press(open);
    await settle();
    fireEvent.change(screen.getByRole("textbox", { name: label }), { target: { value } });
    press("Save", screen.getByRole("textbox", { name: label }).closest("form")!);
    await settle();
  };

  it("a base keeps its new name, though it was being read again", async () => {
    render(<BaseDetail id={ID} />, { wrapper: inApp(client) });
    await settle();
    api.hold(BASE, RENAME);
    readAgain(baseKey(scope, ID));
    await edit("Rename", "Name", "After");
    await api.landLatestFirst();
    expect(base["name"]).toBe("After");
    expect(heading()).toBe("After");
  });

  it("a base keeps its new name and its new description, saved one after the other", async () => {
    render(<BaseDetail id={ID} />, { wrapper: inApp(client) });
    await settle();
    api.hold(RENAME);
    await edit("Rename", "Name", "After");
    await edit("Edit description", "Description", "New words");
    await api.landLatestFirst();
    expect(base).toMatchObject({ name: "After", description: "New words" });
    expect(heading()).toBe("After");
    expect(screen.getByText("New words")).toBeTruthy();
  });
});

describe("the workspace's settings", () => {
  it("keep the name just saved, though they were being read again", async () => {
    const READ = "GET /api/v1/workspace";
    const SAVE = "PATCH /api/v1/workspace";
    let stored: Record<string, unknown> = {
      id: "ws",
      name: "Before",
      slug: "test-ws",
      status: "active",
      is_active: true,
      timezone: "UTC",
      utc_offset: "+00:00",
      automation_disclosure: null,
    };
    api.routes[READ] = () => stored;
    api.routes[SAVE] = ({ body }) => (stored = { ...stored, ...body });
    api.routes["GET /api/v1/timezones"] = () => ({ timezones: [], suggested: [] });
    render(<WorkspaceSettings />, { wrapper: inApp(client) });
    await settle();
    type("workspace-name", "After");
    api.hold(READ, SAVE);
    readAgain(workspaceKey(scope));
    fireEvent.submit(document.querySelector("[data-workspace-form]")!);
    await settle();
    await api.landLatestFirst();
    expect(stored["name"]).toBe("After");
    expect(field("workspace-name").value).toBe("After");
  });
});

it("a payment that succeeded stays so, though a read from before it lands after", async () => {
  const PAYMENT = "GET /api/v1/billing/payments/{payment_id}";
  const now = new Date().toISOString();
  let status = "pending";
  const payment = () => ({ id: ID, status, amount: "99.00", currency: "EGP", created_at: now });
  api.routes["GET /api/v1/workspace"] = () => ({ id: "ws", timezone: "UTC" });
  api.routes["GET /api/v1/invoices"] = () => [
    { id: ID, purpose: "checkout", status: "open", period_start: now, period_end: now },
  ];
  api.routes["GET /api/v1/invoices/{invoice_id}/payments"] = () => [payment()];
  api.routes[PAYMENT] = payment;
  api.hold(PAYMENT);
  render(<ReturnPage />, { wrapper: inApp(client) });
  await settle();
  // The person goes to the bank's app and back, twice; the payment goes through in between.
  const visibility = vi.spyOn(document, "visibilityState", "get");
  const leaveAndReturn = async () => {
    for (const state of ["hidden", "visible"] as const) {
      visibility.mockReturnValue(state);
      fireEvent(document, new Event("visibilitychange"));
      await settle();
    }
  };
  await leaveAndReturn();
  status = "succeeded";
  await leaveAndReturn();
  expect(api.waiting(PAYMENT)).toBe(2);
  await api.landLatestFirst();
  expect(document.querySelector("[data-payment-status]")!.getAttribute("data-payment-status")).toBe(
    "succeeded",
  );
  visibility.mockRestore();
});
