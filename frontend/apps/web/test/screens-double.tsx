/**
 * What the tests of whole screens share: a signed-in owner over a `HeldApi`, and the records those
 * screens read. The file that uses it mocks the session, the workspace and the navigation.
 */
import { fireEvent, within } from "@testing-library/react";

import { createQueryClient } from "../lib/query-client";
import { ConversationDouble } from "./conversation-double";
import type { HeldApi } from "./held-api";
import { Refusal } from "./held-api";

export const ME = "11111111-1111-4111-8111-111111111111";
export const ID = ConversationDouble.id;
export const scope = { workspaceId: "ws", sessionGeneration: 1 };
export const page = (items: unknown[], next: string | null = null) => ({
  items,
  next_cursor: next,
});

const at = "2026-11-01T10:00:00Z";
export const LEAD = {
  id: ID,
  contact_id: null,
  conversation_id: null,
  name: "Test Lead",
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
  created_at: at,
  updated_at: at,
};
export const AGENT = {
  id: ID,
  name: "Test Agent",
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
  created_at: at,
  updated_at: at,
  knowledge_unreachable: false,
};
export const WORKSPACE = {
  id: "ws",
  name: "Test Workspace",
  slug: "test-ws",
  status: "active",
  is_active: true,
  timezone: "UTC",
  utc_offset: "+00:00",
  automation_disclosure: null,
};
export const BASE = { id: ID, name: "Price list", description: null, created_at: at };

export function signedIn(api: HeldApi, session: Record<string, unknown> = {}) {
  return {
    status: "signed-in",
    profile: { id: ME, full_name: "Test Owner", email: "owner@example.test", workspaces: [] },
    profileLoaded: true,
    reloadProfile: () => Promise.resolve(null),
    session: { api: api.client, ...session },
  };
}

export const ownersWorkspace = {
  workspaceId: "ws",
  workspaceName: "Test Workspace",
  scope,
  role: "tenant_owner",
  liveState: { kind: "open" },
  decision: { fullState: false },
  recheck: () => Promise.resolve(),
  gates: { subscription_status: "active" },
  allowance: null,
};

/** The app's own client; what is asked again after a failure is asked at once. */
export function clientInAHurry() {
  const client = createQueryClient();
  client.setDefaultOptions({ queries: { retry: 1, retryDelay: 0, refetchOnWindowFocus: false } });
  return client;
}

/** Every record the screens below read, as it is stored. */
export function routesFor(api: HeldApi): void {
  Object.assign(api.routes, {
    "GET /api/v1/workspace/members": () => ({
      members: [
        {
          id: "m1",
          user_id: ME,
          full_name: "Test Owner",
          email: "owner@example.test",
          role: "tenant_owner",
          status: "active",
          joined_at: at,
        },
      ],
    }),
    "GET /api/v1/invitations": () => [],
    "GET /api/v1/leads/{lead_id}": () => LEAD,
    "GET /api/v1/leads/{lead_id}/notes": () => page([]),
    "GET /api/v1/leads/{lead_id}/activity": () => page([]),
    "GET /api/v1/leads": () => page([LEAD]),
    "GET /api/v1/leads/statistics": () => ({
      total: 1,
      open_leads: 1,
      unassigned: 1,
      by_status: { new: 1 },
    }),
    "GET /api/v1/contacts": () =>
      page([{ id: ID, display_name: "Test Customer", wa_id: "201000000000", lead: null }], "c1"),
    "GET /api/v1/whatsapp/accounts": () => ({
      accounts: [
        {
          id: ID,
          status: "active",
          display_phone_number: "+20 100 000 0000",
          display_name: "Test Number",
          verified_name: null,
          waba_id: "1",
          phone_number_id: "2",
          created_at: at,
        },
      ],
    }),
    "GET /api/v1/whatsapp/accounts/{account_id}/messaging-limit": () => ({ known: false }),
    "GET /api/v1/channel-connections": () => [],
    "GET /api/v1/agents": () => [AGENT],
    "GET /api/v1/agents/{agent_id}": () => AGENT,
    "GET /api/v1/agents/{agent_id}/tools": () => [],
    "GET /api/v1/agents/available-tools": () => [
      { name: "search_knowledge", description: "x", parameters: {} },
    ],
    "GET /api/v1/agents/options": () => ({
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
    }),
    "GET /api/v1/workspace": () => WORKSPACE,
    "GET /api/v1/timezones": () => ({ timezones: [], suggested: [] }),
    "GET /api/v1/knowledge/bases": () => [BASE],
    "GET /api/v1/knowledge/bases/{knowledge_base_id}": () => BASE,
    "GET /api/v1/knowledge/documents": () => page([]),
    "GET /api/v1/invoices": () => [],
    "GET /api/v1/audit-logs": () => [],
  });
}

/** From now on every read is refused, as while the server cannot be reached. */
export function readsFail(api: HeldApi, status = 503): void {
  for (const name of Object.keys(api.routes)) {
    if (name.startsWith("GET ")) api.routes[name] = () => new Refusal(status, "x");
  }
}

export const field = (name: string) =>
  document.querySelector<HTMLInputElement>(`[data-field="${name}"]`)!;
export const type = (name: string, value: string) =>
  fireEvent.change(field(name), { target: { value } });
export const button = (name: string | RegExp, inside: HTMLElement = document.body) =>
  within(inside).getByRole<HTMLButtonElement>("button", { name });
