// @vitest-environment jsdom
/**
 * LC-06: a language the person chooses is the one the account keeps, even while the background save
 * of an account that had none is still on its way (TJ-07 in frontend.yml 52880210712: the choice was
 * answered 200, and the next e-mail came in the old language).
 *
 * The API is a double that behaves like the real one where it matters: a save counts when it lands,
 * not when it is sent, and the test decides when each one lands. The components are the real ones.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { messagesFor } from "@wasla/i18n";

import { AccountPage } from "../components/account/account-page";
import { LocaleReconciler } from "../components/account/locale-reconciler";
import { AccountMenu } from "../components/app/account-menu";

type Save = { locale: string; land: (status?: number) => void };
let saves: Save[] = [];
let kept: string | null = null;
let person = 0;

function save(locale: string) {
  return new Promise((resolve) => {
    saves.push({
      locale,
      land: (status = 200) => {
        if (status === 200) kept = locale;
        resolve(
          status === 200
            ? { data: { locale }, response: new Response("{}", { status }) }
            : {
                error: { error: { code: "internal_error" } },
                response: new Response("{}", { status }),
              },
        );
      },
    });
  });
}

const api = {
  GET: () => Promise.resolve({ data: [], response: new Response("[]", { status: 200 }) }),
  PATCH: (_path: string, init: { body: { locale: string } }) => save(init.body.locale),
};

let context: unknown;
vi.mock("../components/session-provider", () => ({ useSession: () => context }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/settings/account",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("../components/app/workspace-context", () => ({
  useWorkspace: () => ({
    workspaceId: "ws",
    workspaceName: "Test workspace",
    scope: { workspaceId: "ws", sessionGeneration: 1 },
    role: "tenant_owner",
    recheck: vi.fn(() => Promise.resolve()),
    gates: { subscription_status: "active" },
    allowance: null,
  }),
}));

globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;

function Wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <NextIntlClientProvider locale="en" messages={messagesFor("en")} timeZone="UTC">
        {children}
      </NextIntlClientProvider>
    </QueryClientProvider>
  );
}

const submitted = vi.fn();

beforeEach(() => {
  saves = [];
  kept = null;
  person += 1;
  submitted.mockReset();
  vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(submitted);
  vi.spyOn(HTMLFormElement.prototype, "requestSubmit").mockImplementation(submitted);
  context = {
    status: "signed-in",
    // A new person each time: what the page remembers, it remembers per person.
    profile: {
      id: `person-${person}`,
      full_name: "Test Owner",
      email: "owner@example.test",
      has_password: true,
      google_connected: false,
      locale: null,
    },
    profileLoaded: true,
    reloadProfile: vi.fn(() => Promise.resolve()),
    session: { api, googleLinkUrl: vi.fn() },
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

/** Every save lands, the ones sent later first: the order a slow first save makes. */
async function landLatestFirst() {
  for (let left = 20; saves.some((one) => one.locale !== "done") && left > 0; left -= 1) {
    const open = saves.filter((one) => one.locale !== "done");
    const last = open[open.length - 1]!;
    last.land();
    last.locale = "done";
    await settle();
  }
}

function choose() {
  fireEvent.click(screen.getByRole("radio", { name: "العربية" }));
  fireEvent.click(document.querySelector('[data-action="save-language"]')!);
}

describe("the language the person chose is the one the account keeps", () => {
  it("on the account page, while the background save is still open", async () => {
    render(
      <>
        <LocaleReconciler />
        <AccountPage />
      </>,
      { wrapper: Wrapper },
    );
    await waitFor(() => expect(saves.map((one) => one.locale)).toEqual(["en"]));
    choose();
    await settle();
    await landLatestFirst();
    expect(saves).toHaveLength(2);
    expect(kept).toBe("ar");
    expect(submitted).toHaveBeenCalledTimes(1);
  });

  it("in the account menu, while the background save is still open", async () => {
    render(
      <>
        <LocaleReconciler />
        <AccountMenu workspaceName="Test workspace" roleLabel="Owner" />
      </>,
      { wrapper: Wrapper },
    );
    await waitFor(() => expect(saves.map((one) => one.locale)).toEqual(["en"]));
    fireEvent.click(screen.getByRole("button", { name: /Account/ }));
    fireEvent.click(await screen.findByRole("button", { name: "العربية" }));
    await settle();
    await landLatestFirst();
    expect(saves).toHaveLength(2);
    expect(kept).toBe("ar");
  });

  it("when the background save fails, the choice is still sent", async () => {
    render(
      <>
        <LocaleReconciler />
        <AccountPage />
      </>,
      { wrapper: Wrapper },
    );
    await waitFor(() => expect(saves).toHaveLength(1));
    choose();
    saves[0]!.land(500);
    await waitFor(() => expect(saves).toHaveLength(2));
    saves[1]!.land();
    await waitFor(() => expect(submitted).toHaveBeenCalledTimes(1));
    expect(kept).toBe("ar");
  });
});
