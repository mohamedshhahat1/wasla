// @vitest-environment jsdom
/**
 * What a person is typing survives the record being read again: a live update, a colleague's save,
 * their own save of it. The fields they did not touch follow the record.
 */
import type { QueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentDetail } from "../components/ai/agent-detail";
import { LeadDetail } from "../components/customers/lead-detail";
import { WorkspaceSettings } from "../components/settings/workspace-settings";
import { followRecord } from "../lib/draft";
import { HeldApi, inApp, settle } from "./held-api";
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
  WORKSPACE,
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
afterEach(() => cleanup());

interface Form {
  name: string;
  screen: ReactNode;
  read: string;
  save: string;
  record: Record<string, unknown>;
  /** The field being typed in and another one: the form's name for it, the API's. */
  mine: [string, string];
  theirs: [string, string];
  press: () => void;
}
const section = (name: string) => document.querySelector<HTMLElement>(`[data-section="${name}"]`)!;
const FORMS: Form[] = [
  {
    name: "an agent",
    screen: <AgentDetail id={ID} />,
    read: "GET /api/v1/agents/{agent_id}",
    save: "PATCH /api/v1/agents/{agent_id}",
    record: AGENT,
    mine: ["name", "name"],
    theirs: ["description", "description"],
    press: () => fireEvent.click(document.querySelector('[data-action="save-agent"]')!),
  },
  {
    name: "a lead",
    screen: <LeadDetail id={ID} />,
    read: "GET /api/v1/leads/{lead_id}",
    save: "PATCH /api/v1/leads/{lead_id}",
    record: LEAD,
    mine: ["name", "name"],
    theirs: ["email", "email"],
    press: () => fireEvent.click(button("Save", section("name"))),
  },
  {
    name: "the workspace's settings",
    screen: <WorkspaceSettings />,
    read: "GET /api/v1/workspace",
    save: "PATCH /api/v1/workspace",
    record: WORKSPACE,
    mine: ["workspace-name", "name"],
    theirs: ["workspace-slug", "slug"],
    press: () => fireEvent.submit(document.querySelector("[data-workspace-form]")!),
  },
];

describe.each(FORMS)("$name", (form) => {
  let stored: Record<string, unknown>;
  let saves: number;
  beforeEach(async () => {
    stored = form.record;
    saves = 0;
    api.routes[form.read] = () => stored;
    // The server trims what it stores.
    api.routes[form.save] = ({ body }) => {
      const clean = Object.fromEntries(
        Object.entries(body).map(([key, value]) => [
          key,
          typeof value === "string" ? value.trim() : value,
        ]),
      );
      saves += 1;
      return (stored = { ...stored, ...clean, updated_at: `2026-11-02T10:0${saves}:00Z` });
    };
    render(form.screen, { wrapper: inApp(client) });
    await settle();
  });

  it("keeps what is typed when a colleague saves another field, which is shown", async () => {
    type(form.mine[0], "Half a na");
    stored = { ...stored, [form.theirs[1]]: "theirs", updated_at: "2026-11-02T10:00:00Z" };
    void client.invalidateQueries();
    await settle();
    expect(field(form.mine[0]).value).toBe("Half a na");
    expect(field(form.theirs[0]).value).toBe("theirs");
  });

  it("keeps what is typed after Save was pressed, and shows what was stored", async () => {
    api.hold(form.save);
    type(form.mine[0], "  Mine  ");
    form.press();
    await settle();
    type(form.theirs[0], "typed-later");
    await api.landLatestFirst();
    expect(field(form.mine[0]).value).toBe("Mine");
    expect(field(form.theirs[0]).value).toBe("typed-later");
  });
});

it("the bases chosen for an agent stay chosen while the agent is read again", async () => {
  const grant = { name: "search_knowledge", enabled: true, config: null, updated_at: "1" };
  api.routes["GET /api/v1/agents/{agent_id}/tools"] = () => [grant];
  api.routes["GET /api/v1/knowledge/bases"] = () => [BASE];
  render(<AgentDetail id={ID} />, { wrapper: inApp(client) });
  await settle();
  const base = () => screen.queryByRole("checkbox", { name: BASE.name });
  expect(base()).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "Only these" }));
  fireEvent.click(base()!);
  await settle();
  const ticked = () =>
    base()?.getAttribute("aria-checked") ?? String((base() as HTMLInputElement | null)?.checked);
  expect(ticked()).toBe("true");
  api.routes["GET /api/v1/agents/{agent_id}/tools"] = () => [{ ...grant, updated_at: "2" }];
  void client.invalidateQueries();
  await settle();
  expect(ticked()).toBe("true");
});

it("a list is one field: changed, it is kept whole", () => {
  const before = { name: "a", tags: ["x"] };
  expect(
    followRecord({ name: "a", tags: ["x", "mine"] }, before, { name: "b", tags: ["y"] }),
  ).toEqual({ name: "b", tags: ["x", "mine"] });
});
