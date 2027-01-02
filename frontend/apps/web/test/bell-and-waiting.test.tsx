// @vitest-environment jsdom
/**
 * Who is waiting, how many, and what the bell says: "waiting" is a customer with no reply yet, not
 * a conversation nobody opened; the numbers are the API's own, past a hundred; and the bell speaks
 * of a channel that stopped working, not of unread messages alone.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import type { QueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConnectionCard } from "../components/app/connection-card";
import { ActivityPanel, WaitingPanel } from "../components/app/home-panels";
import { Notices } from "../components/app/notices";
import { alertsOf, brokenHealth } from "../lib/alerts";
import { disabledWords } from "../lib/channels";
import { tabOf, viewOfTab } from "../lib/inbox/tabs";
import { DEFAULT_VIEW, listQuery, parseView, viewParams } from "../lib/inbox/view";
import { PLATFORM_ACTIONS, WORDED_ACTIONS } from "../lib/team/activity";
import { HeldApi, inApp, settle } from "./held-api";
import {
  AGENT,
  clientInAHurry,
  ID,
  ownersWorkspace,
  page,
  routesFor,
  signedIn,
} from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: vi.fn() };
  return {
    useRouter: () => router,
    usePathname: () => "/",
    useSearchParams: () => new URLSearchParams(),
  };
});

const COUNTS = { open: 412, unread: 3, awaiting_reply: 137, mine: 5, unassigned: 9 };
const asked: Record<string, unknown>[] = [];
const conversation = (id: string, name: string) => ({
  id,
  participant: { display_name: name, handle: "+20 100 000 0001" },
  unread_count: 0,
  last_message: null,
  last_message_at: "2026-11-01T10:00:00Z",
  priority: "normal",
});
const connection = (health: string, status = "active") => ({
  id: ID,
  channel: "whatsapp",
  status,
  health,
  external_account_id: "1",
  counts_toward_capacity: true,
  disabled_at: null,
  disabled_reason: null,
  ownership_started_at: "2026-11-01T10:00:00Z",
});

beforeEach(() => {
  api = new HeldApi();
  client = clientInAHurry();
  context.session = signedIn(api);
  context.workspace = { ...ownersWorkspace, decision: { fullState: null, banners: [] } };
  routesFor(api);
  asked.length = 0;
  Object.assign(api.routes, {
    "GET /api/v1/conversations/counts": () => COUNTS,
    "GET /api/v1/conversations/unread-summary": () => ({
      unread_messages: 3,
      unread_conversations: 3,
    }),
    "GET /api/v1/conversations": ({ query }: { query: Record<string, unknown> }) => {
      asked.push(query);
      return page(
        query.awaiting_reply
          ? [conversation(ID, "Nobody Answered")]
          : query.unread
            ? [conversation(ID, "Nobody Read")]
            : [],
      );
    },
    "GET /api/v1/channel-connections": () => [connection("ok")],
    "GET /api/v1/agents": () => [{ ...AGENT, is_default: true }],
  });
});
afterEach(() => {
  cleanup();
  client.clear();
});

describe("waiting for a reply", () => {
  it("home lists who has had no reply, and counts all of them", async () => {
    render(<WaitingPanel />, { wrapper: inApp(client) });
    await settle();
    expect(screen.getByText("Nobody Answered")).toBeTruthy();
    expect(screen.getByText("137 conversations")).toBeTruthy();
    expect(asked).toEqual([{ awaiting_reply: true, limit: 6 }]);
    expect(screen.getByRole("link", { name: "Open inbox" }).getAttribute("href")).toBe(
      "/inbox?waiting=1",
    );
  });

  it("is a view of the inbox of its own, in the address and in the request", () => {
    const view = viewOfTab("waiting", { ...DEFAULT_VIEW, unread: true, mode: "ai" });
    expect(view).toEqual({ ...DEFAULT_VIEW, waiting: true, mode: "ai" });
    expect(tabOf(view)).toBe("waiting");
    expect(parseView(viewParams(view))).toEqual(view);
    expect(listQuery(view, null, null, 30)).toEqual({
      limit: 30,
      mode: "ai",
      awaiting_reply: true,
    });
    expect(viewOfTab("unread", view).waiting).toBe(false);
  });
});

describe("the bell", () => {
  const bell = () => document.querySelector("[data-notices-trigger]")!;
  const open = async () => {
    fireEvent.click(bell());
    await settle();
    return within(screen.getByRole("dialog"));
  };

  it("says that a channel stopped working, and leads to it", async () => {
    api.routes["GET /api/v1/channel-connections"] = () => [connection("auth_failed")];
    render(<Notices unread={0} />, { wrapper: inApp(client) });
    await settle();
    expect(bell().getAttribute("aria-label")).toBe("Notifications: 1 thing needs attention");
    const panel = await open();
    const link = panel.getByRole("link", { name: /access token stopped working/ });
    expect(link.getAttribute("href")).toBe(`/channels/${ID}`);
    expect(link.textContent).toContain("+20 100 000 0000");
    expect(panel.getByText("Nobody Read")).toBeTruthy();
  });

  it("hears of it without the page being opened again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<Notices unread={0} />, { wrapper: inApp(client) });
      await settle();
      expect(bell().getAttribute("aria-label")).toBe("Notifications");
      api.routes["GET /api/v1/channel-connections"] = () => [
        connection("provider_disconnected", "disabled"),
      ];
      await vi.advanceTimersByTimeAsync(60_000);
      await settle();
      expect(bell().getAttribute("aria-label")).toBe("Notifications: 1 thing needs attention");
    } finally {
      vi.useRealTimers();
    }
  });

  it("says nothing of its own while all is well", async () => {
    render(<Notices unread={2} />, { wrapper: inApp(client) });
    await settle();
    expect(bell().getAttribute("aria-label")).toBe("Notifications: 2 unread");
    const panel = await open();
    expect(document.querySelector("[data-alert]")).toBeNull();
    expect(panel.getByText("Nobody Read")).toBeTruthy();
  });

  it("weighs each fault, and who can put it right", () => {
    const facts = {
      role: "tenant_owner" as const,
      connections: undefined,
      agents: undefined,
      banners: [],
      allowance: null,
    };
    expect(alertsOf(facts)).toEqual([]);
    expect(brokenHealth({ id: ID, status: "active", health: "rate_limited" })).toBeNull();
    expect(brokenHealth({ id: ID, status: "disabled", health: "auth_failed" })).toBeNull();
    expect(
      brokenHealth({ id: ID, status: "released", health: "provider_disconnected" }),
    ).toBeNull();
    const spent = { limit: 10, remaining: 0, over_limit: false };
    const off = { id: ID, status: "disabled", is_default: true };
    const all = {
      ...facts,
      connections: [{ id: ID, status: "active", health: "webhook_unhealthy" }],
      agents: [off],
      banners: [
        { key: "payment", tone: "danger", dismissible: false },
        { key: "trial", tone: "info", dismissible: true },
      ] as const,
      allowance: spent,
    };
    expect(alertsOf(all).map((alert) => [alert.key, alert.href])).toEqual([
      [`channel:${ID}`, `/channels/${ID}`],
      ["payment", "/billing"],
      ["allowance", "/billing"],
      ["no-agent", `/ai/agents/${ID}`],
    ]);
    const member = alertsOf({ ...all, role: "member", banners: [] });
    expect(member.map((alert) => alert.href)).toEqual([`/channels/${ID}`, null, null]);
  });
});

describe("a channel's state in words", () => {
  it("the sidebar never says connected over a number Meta refuses", async () => {
    api.routes["GET /api/v1/channel-connections"] = () => [connection("permission_missing")];
    render(<ConnectionCard />, { wrapper: inApp(client) });
    await settle();
    expect(screen.queryByText("WhatsApp connected")).toBeNull();
    expect(screen.getByRole("link", { name: /A channel stopped working/ })).toBeTruthy();
  });

  it("a number Meta disconnected is not said to be off by the plan", () => {
    expect(disabledWords("provider_disconnected")).toBe("disabledByMeta");
    expect(disabledWords("manual")).toBe("disabledManually");
    expect(disabledWords("capacity_reduction_automatic")).toBe("disabledByPlan");
  });
});

describe("the team's activity", () => {
  const entry = (action: string) => ({
    id: action,
    action,
    actor_kind: "system",
    actor_id: null,
    actor_label: null,
    target_type: null,
    target_label: null,
    metadata: null,
    occurred_at: "2026-11-01T10:00:00Z",
  });

  it("is said in words, and one this version does not know is never its code", async () => {
    api.routes["GET /api/v1/audit-logs"] = () => [
      entry("whatsapp_account_connected"),
      entry("something_newer_than_this_app"),
    ];
    render(<ActivityPanel />, { wrapper: inApp(client) });
    await settle();
    expect(screen.getByText("connected a WhatsApp number")).toBeTruthy();
    expect(screen.getByText("made a change")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/whatsapp_account|something_newer/);
  });

  it("covers every action the API has: in words, or never in a workspace's log", () => {
    const file = join(process.cwd(), "../../packages/api-client/openapi.json");
    const contract = JSON.parse(readFileSync(file, "utf8")) as {
      components: { schemas: { AuditAction: { enum: string[] } } };
    };
    const known = [...WORDED_ACTIONS, ...PLATFORM_ACTIONS].sort();
    expect(known).toEqual([...contract.components.schemas.AuditAction.enum].sort());
  });
});
