// @vitest-environment jsdom
/**
 * The activity log in words: a role, a tool, a plan and a channel by name and never by code, the
 * viewer by their own name (the sentence's verb is in the third person), and no act lost where one
 * page of the log ends and the next begins.
 */
import type { QueryClient } from "@tanstack/react-query";
import { cleanup, render } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Locale } from "@wasla/i18n";
import { messagesFor } from "@wasla/i18n";

import { ChannelsList } from "../components/app/channels/channels-list";
import { EmbeddedSignupPage } from "../components/app/channels/embedded-signup";
import { ActivityPanel } from "../components/app/home-panels";
import { LeadDetail } from "../components/customers/lead-detail";
import { ActivityLog } from "../components/settings/activity-log";
import { everyDay } from "../lib/billing/daily";
import { mergePages, nextUntil } from "../lib/team/activity";
import { HeldApi, inApp, Refusal, settle } from "./held-api";
import {
  clientInAHurry,
  ID,
  ME,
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
  const search = new URLSearchParams();
  return { useRouter: () => router, usePathname: () => "/", useSearchParams: () => search };
});

const entry = (action: string, target: [string, string] | null, metadata: unknown = null) => ({
  id: action,
  action,
  actor_kind: "user",
  actor_id: ME,
  actor_label: "owner@example.test",
  target_type: target?.[0] ?? null,
  target_id: null,
  target_label: target?.[1] ?? null,
  tenant_id: "ws",
  occurred_at: "2027-01-02T10:00:00.123456Z",
  metadata,
});

beforeEach(() => {
  api = new HeldApi();
  client = clientInAHurry();
  context.session = signedIn(api);
  context.workspace = ownersWorkspace;
  routesFor(api);
});
afterEach(cleanup);

async function open(one: ReactNode, locale: Locale = "en") {
  const App = inApp(client);
  render(
    <App>
      <NextIntlClientProvider locale={locale} messages={messagesFor(locale)} timeZone="UTC">
        {one}
      </NextIntlClientProvider>
    </App>,
  );
  await settle();
  return document.body.textContent ?? "";
}

describe("what an entry names", () => {
  beforeEach(() => {
    api.routes["GET /api/v1/billing/plans"] = () => [{ code: "starter", name: "Starter plan" }];
    api.routes["GET /api/v1/audit-logs"] = () => [
      entry("agent_tool_granted", ["agent_tool", "search_knowledge"]),
      entry("subscription_started", ["subscription", "starter"]),
      entry("subscription_plan_changed", ["subscription", "custom-4f1c"]),
      entry("channel_connection_connected", ["channel_connection", "whatsapp"]),
      entry("channel_capacity_reduction_opened", ["channel_capacity_reduction", "plan_downgrade"]),
      entry("member_role_changed", ["membership", "mona@example.test"], {
        role: "tenant_admin",
        previous_role: "member",
      }),
    ];
  });

  it("is said by its name, or not at all", async () => {
    const shown = await open(<ActivityLog />);
    for (const word of ["Search your knowledge", "Starter plan", "WhatsApp", "Administrator"])
      expect(shown).toContain(word);
    expect(shown).toContain("mona@example.test");
    expect(shown).not.toMatch(/search_knowledge|custom-4f1c|plan_downgrade|tenant_admin/);
  });

  it("speaks of the viewer by name, on the page and on Home", async () => {
    expect(await open(<ActivityLog />, "ar")).toContain("Test Owner (أنت)");
    cleanup();
    expect(await open(<ActivityPanel />, "ar")).toContain("Test Owner (أنت)");
  });

  it("speaks of the viewer by name in a lead's own activity", async () => {
    api.routes["GET /api/v1/leads/{lead_id}/activity"] = () =>
      page([
        {
          id: "a1",
          kind: "assigned",
          actor_kind: "user",
          actor_id: ME,
          data: { to: ME },
          created_at: "2027-01-02T10:00:00Z",
        },
      ]);
    const shown = await open(<LeadDetail id={ID} />, "ar");
    expect(shown.split("Test Owner (أنت)")).toHaveLength(3);
  });
});

it("one act written as two entries is not cut by the end of a page", () => {
  const at = "2027-01-02T10:00:00.123456Z";
  const until = nextUntil([{ occurred_at: at }])!;
  // The API answers what is before `until`: the other half of the act is.
  expect(Date.parse(until)).toBeGreaterThan(Date.parse(at));
  expect(mergePages([[{ id: "1" }], [{ id: "1" }, { id: "2" }]]).map((row) => row.id)).toEqual([
    "1",
    "2",
  ]);
  // A whole page of one moment: the same question is not asked for ever.
  expect(nextUntil([{ occurred_at: at }], until)).toBe(at);
});

it("the days of the usage chart are all there, the quiet ones as zero", () => {
  const window = { since: "2026-12-30T13:00:00Z", until: "2027-01-02T13:00:00Z" };
  const points = [
    { day: "2026-12-30T00:00:00Z", quantity: 2 },
    { day: "2026-12-30T00:00:00Z", quantity: 1 },
    { day: "2027-01-02T00:00:00Z", quantity: 4 },
  ];
  expect(everyDay({ window, points }).map((day) => day.value)).toEqual([3, 0, 0, 4]);
  expect(everyDay({ window, points: [] })).toEqual([]);
  // It ends before midnight: that day has not begun.
  expect(everyDay({ window: { ...window, until: "2027-01-02T00:00:00Z" }, points })).toHaveLength(
    3,
  );
});

describe("channels that could not be read", () => {
  it("are said once, with a way to ask again", async () => {
    for (const path of ["channel-connections", "billing/channel-capacity", "whatsapp/accounts"])
      api.routes[`GET /api/v1/${path}`] = () => new Refusal(503, "x");
    const shown = await open(<ChannelsList />);
    expect(shown.split("The channels could not be loaded.")).toHaveLength(2);
    expect(shown).toContain("Try again");
  });

  it("do not make connecting with Meta look unavailable", async () => {
    api.routes["GET /api/v1/whatsapp/embedded-signup/config"] = () => new Refusal(503, "x");
    await open(<EmbeddedSignupPage />);
    expect(document.querySelector('[data-testid="es-disabled"]')).toBeNull();
    expect(document.querySelector("[data-card-error]")).not.toBeNull();
  });
});
