// @vitest-environment jsdom
/**
 * A button that is working takes no second press. Three ways a double press got through: the page
 * was too busy to draw the button as busy before the second press (the plan page's three checkouts
 * in frontend.yml 52888078942), the panel it sits in was already closing but still on screen, and
 * nothing said it was busy at all. Each one here sent something twice: a note, a template message
 * to the customer, a payment.
 *
 * The screens sit in the app's own `Providers`; the API is a double that counts.
 */
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { messagesFor } from "@wasla/i18n";

import { AccountPage } from "../components/account/account-page";
import { LeadBoard } from "../components/app/home-panels";
import { VerifyForm } from "../components/auth/verify-form";
import { PlanPage } from "../components/billing/plan-page";
import { LeadDetail } from "../components/customers/lead-detail";
import { BaseDetail } from "../components/knowledge/base-detail";
import { Providers } from "../components/providers";
import { bubbles, ConversationDouble, OpenConversation } from "./conversation-double";
import { atOnce, HeldApi, Refusal, settle } from "./held-api";

const ME = "11111111-1111-4111-8111-111111111111";
const ID = ConversationDouble.id;

let api: HeldApi;
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({
  useSession: () => context.session,
  SessionProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: vi.fn() };
  const search = new URLSearchParams();
  return { useRouter: () => router, usePathname: () => "/", useSearchParams: () => search };
});

const signOutEverywhere = vi.fn(() => new Promise<void>(() => undefined));

beforeEach(() => {
  api = new HeldApi();
  signOutEverywhere.mockClear();
  context.session = {
    status: "signed-in",
    profile: {
      id: ME,
      full_name: "Test Owner",
      email: "owner@example.test",
      has_password: true,
      google_connected: false,
      locale: "en",
    },
    profileLoaded: true,
    reloadProfile: () => Promise.resolve(null),
    session: { api: api.client, signOutEverywhere, googleLinkUrl: () => null },
  };
  context.workspace = {
    workspaceId: "ws",
    workspaceName: "Test workspace",
    scope: { workspaceId: "ws", sessionGeneration: 1 },
    role: "tenant_owner",
    liveState: { kind: "open" },
    recheck: () => Promise.resolve(),
    gates: { subscription_status: "active" },
    allowance: null,
  };
  api.routes["GET /api/v1/workspace/members"] = () => ({ members: [] });
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
  document.head.querySelector("[data-test-style]")?.remove();
});

async function open(page: ReactNode) {
  render(
    <NextIntlClientProvider locale="en" messages={messagesFor("en")} timeZone="UTC">
      <Providers locale="en" dir="ltr">
        {page}
      </Providers>
    </NextIntlClientProvider>,
  );
  await settle();
}

const page = (items: unknown[]) => ({ items, next_cursor: null });
const button = (name: string | RegExp, inside: HTMLElement = document.body) =>
  within(inside).getByRole<HTMLButtonElement>("button", { name });

/** Two presses on a page too busy to run a single timer between them. */
async function pressTwice(target: () => HTMLElement) {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  fireEvent.click(target());
  await atOnce();
  fireEvent.click(target());
  await atOnce();
  vi.useRealTimers();
  await settle();
}

/** The panels' closing animation, which jsdom does not load: a closed one stays until it ends. */
function panelsTakeTimeToClose() {
  const style = document.createElement("style");
  style.dataset["testStyle"] = "";
  style.textContent = '[data-state="closed"] { animation-name: closing; }';
  document.head.append(style);
}

const LEAD = {
  id: ID,
  contact_id: null,
  conversation_id: null,
  name: "Test Lead",
  status: "new",
  next_statuses: ["contacted"],
  source: "manual",
  score: 10,
  assigned_to_id: null,
  tags: [],
  custom_fields: {},
  human_verified_fields: [],
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-11-01T10:00:00Z",
};

describe("pressed twice before the page could say it was busy", () => {
  it("moves a lead on Home's board once, and names the stage the board shows (LD-03)", async () => {
    const MOVE = "POST /api/v1/leads/{lead_id}/status";
    const bodies: unknown[] = [];
    api.routes["GET /api/v1/leads"] = ({ query }) =>
      page((query["status"] as string[])[0] === "new" ? [LEAD] : []);
    api.routes[MOVE] = ({ body }) => {
      bodies.push(body);
      return { ...LEAD, status: "contacted", next_statuses: ["qualified"] };
    };
    api.hold(MOVE);
    await open(<LeadBoard />);
    await pressTwice(() => button(/: Test Lead$/));
    await api.landLatestFirst();
    expect(bodies).toEqual([{ status: "contacted", expected_status: "new" }]);
  });

  it("adds a note once", async () => {
    const ADD = "POST /api/v1/leads/{lead_id}/notes";
    api.routes["GET /api/v1/leads/{lead_id}"] = () => LEAD;
    api.routes["GET /api/v1/leads/{lead_id}/notes"] = () => page([]);
    api.routes["GET /api/v1/leads/{lead_id}/activity"] = () => page([]);
    api.hold(ADD);
    await open(<LeadDetail id={ID} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Add a note" }), {
      target: { value: "Call back on Sunday" },
    });
    await pressTwice(() => button("Add note"));
    expect(api.sent(ADD)).toBe(1);
  });
});

describe("a payment", () => {
  const PAY = "POST /api/v1/billing/checkout";
  const FREE = {
    id: "plan-free",
    code: "free",
    name: "Free",
    description: null,
    version: 1,
    price: "0.00",
    currency: "EGP",
    interval: "monthly",
    trial_days: 0,
    limits: [],
    billing_required: false,
    is_custom: false,
    prices: [],
  };
  const upgrade = () => button(/Pro/);

  beforeEach(async () => {
    api.routes["GET /api/v1/workspace"] = () => ({ id: "ws", timezone: "UTC" });
    api.routes["GET /api/v1/billing/subscription"] = () => ({
      entitlements: [],
      subscription: {
        id: "sub",
        status: "active",
        plan: FREE,
        plan_price: null,
        plan_version_id: "v1",
        current_period_start: "2026-11-01T00:00:00Z",
        current_period_end: "2026-12-01T00:00:00Z",
        billing_anchor_at: "2026-11-01T00:00:00Z",
        trial_ends_at: null,
        cancel_at_period_end: false,
        cancelled_at: null,
        ended_at: null,
        scheduled_change: null,
        revision: 1,
      },
    });
    api.routes["GET /api/v1/billing/plans"] = () => [
      FREE,
      {
        ...FREE,
        id: "plan-pro",
        code: "pro",
        name: "Pro",
        price: "99.00",
        billing_required: true,
        prices: [
          { id: "p", amount: "99.00", currency: "EGP", interval: "monthly", interval_count: 1 },
        ],
      },
    ];
    api.routes["GET /api/v1/billing/summary"] = () => ({
      automatic_renewal: false,
      payment_required: [],
      open_offer: null,
    });
    api.routes["GET /api/v1/billing/custom-offers"] = () => [];
    api.hold(PAY);
    await open(<PlanPage />);
  });

  it("is opened once, however fast the presses come", async () => {
    fireEvent.click(upgrade());
    fireEvent.click(upgrade());
    fireEvent.click(upgrade());
    await settle();
    expect(api.sent(PAY)).toBe(1);
  });

  it("can be tried again after a refusal", async () => {
    api.routes[PAY] = () => new Refusal(409, "checkout_already_started");
    fireEvent.click(upgrade());
    await settle();
    await api.land("first", PAY);
    fireEvent.click(upgrade());
    await settle();
    expect(api.sent(PAY)).toBe(2);
  });

  it("can be tried again by someone who came Back from the payment page", async () => {
    // The page may come back as it was left, with the payment still "opening".
    fireEvent.click(upgrade());
    await settle();
    fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
    await settle();
    fireEvent.click(upgrade());
    await settle();
    expect(api.sent(PAY)).toBe(2);
  });
});

describe("pressed again while its panel closes", () => {
  const { template: TEMPLATE, assign: ASSIGN } = ConversationDouble.requests;

  beforeEach(async () => {
    panelsTakeTimeToClose();
    new ConversationDouble(api);
    api.routes["GET /api/v1/templates"] = () => ({
      templates: [
        {
          id: ID,
          name: "order_ready",
          language: "en",
          category: "utility",
          status: "approved",
          components: [],
          variable_count: 0,
          body_text: "Your order is ready.",
        },
      ],
    });
    api.hold(TEMPLATE, ASSIGN);
    await open(<OpenConversation />);
  });

  it("sends the customer a template once", async () => {
    fireEvent.click(button("Template"));
    await settle();
    fireEvent.click(button(/order_ready/));
    await settle();
    const before = bubbles().length;
    const send = document.querySelector<HTMLElement>("[data-send-template]")!;
    fireEvent.click(send);
    await settle();
    expect(send.isConnected).toBe(true);
    fireEvent.click(send);
    await settle();
    // Each bubble is a message of its own: a second one waits for the first, it is not dropped.
    expect(bubbles()).toHaveLength(before + 1);
  });

  it("assigns a conversation once, and says nothing about a colleague", async () => {
    fireEvent(
      document.querySelector("[data-assign]")!,
      new MouseEvent("pointerdown", { bubbles: true, button: 0 }),
    );
    const mine = await screen.findByRole("menuitem", { name: "Assign to me" });
    fireEvent.click(mine);
    await settle();
    expect(mine.isConnected).toBe(true);
    fireEvent.click(mine);
    await settle();
    await api.landLatestFirst();
    expect(api.sent(ASSIGN)).toBe(1);
    expect(document.querySelector("[data-action-notice]")).toBeNull();
  });
});

describe("pressed again while nothing said it was busy", () => {
  it("sends one new code: a second would make the first one wrong", async () => {
    const SEND = "POST /api/v1/auth/email/verification/send";
    api.hold(SEND);
    await open(<VerifyForm />);
    const resend = () => button("Send a new code");
    fireEvent.click(resend());
    await settle();
    fireEvent.click(resend());
    await settle();
    expect(api.sent(SEND)).toBe(1);
    api.routes[SEND] = () => ({});
    await api.land("first", SEND);
    fireEvent.click(resend());
    await settle();
    expect(api.sent(SEND)).toBe(2);
  });

  it("deletes a knowledge base with its documents once", async () => {
    const DELETE = "DELETE /api/v1/knowledge/bases/{knowledge_base_id}";
    api.routes["GET /api/v1/knowledge/bases/{knowledge_base_id}"] = () => ({
      id: ID,
      name: "Price list",
      description: null,
      created_at: "2026-11-01T10:00:00Z",
    });
    api.routes["GET /api/v1/knowledge/documents"] = () => page([]);
    api.routes[DELETE] = () => new Refusal(409, "knowledge_base_not_empty");
    await open(<BaseDetail id={ID} />);
    fireEvent.click(button("Delete knowledge base"));
    await settle();
    fireEvent.click(button("Delete", screen.getByRole("dialog")));
    await settle();
    expect(api.sent(DELETE)).toBe(1);
    api.hold(DELETE);
    fireEvent.change(within(screen.getByRole("dialog")).getByRole("textbox"), {
      target: { value: "Price list" },
    });
    const confirm = () => button("Delete", screen.getByRole("dialog"));
    fireEvent.click(confirm());
    await settle();
    expect(confirm().getAttribute("aria-busy")).toBe("true");
    fireEvent.click(confirm());
    await settle();
    expect(api.sent(DELETE)).toBe(2);
  });

  it("signs out everywhere once", async () => {
    await open(<AccountPage />);
    fireEvent.click(document.querySelector('[data-action="sign-out-everywhere"]')!);
    await settle();
    fireEvent.change(within(screen.getByRole("dialog")).getByRole("textbox"), {
      target: { value: "owner@example.test" },
    });
    const confirm = () => button("Sign out everywhere", screen.getByRole("dialog"));
    fireEvent.click(confirm());
    await settle();
    fireEvent.click(confirm());
    await settle();
    expect(signOutEverywhere).toHaveBeenCalledTimes(1);
  });
});
