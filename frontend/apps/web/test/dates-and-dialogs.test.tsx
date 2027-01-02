// @vitest-environment jsdom
/**
 * A date is said in the viewer's own time zone - not the server's, which is next-intl's default -
 * and a confirmation that fails says so where the person is looking: in the dialog, not behind it.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import type { QueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AccountPage } from "../components/account/account-page";
import { AccountMenu } from "../components/app/account-menu";
import { GateBanners } from "../components/app/gate-views";
import { HeldApi, inApp, settle } from "./held-api";
import { clientInAHurry, ownersWorkspace, routesFor, signedIn } from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: vi.fn() };
  return {
    useRouter: () => router,
    usePathname: () => "/settings/account",
    useSearchParams: () => new URLSearchParams(),
  };
});

const zone = process.env["TZ"];
beforeEach(() => {
  process.env["TZ"] = "Africa/Cairo";
  api = new HeldApi();
  client = clientInAHurry();
  context.session = signedIn(api, {
    signOutEverywhere: () => Promise.reject(new Error("offline")),
    accountMethods: [],
  });
  context.workspace = { ...ownersWorkspace, decision: { fullState: null, banners: [] } };
  routesFor(api);
});
afterEach(() => {
  cleanup();
  client.clear();
  if (zone === undefined) delete process.env["TZ"];
  else process.env["TZ"] = zone;
});

describe("dates", () => {
  it("the trial's last day is the viewer's day, not the server's", async () => {
    context.workspace = {
      ...ownersWorkspace,
      gates: { trial_ends_at: "2026-11-05T22:30:00Z" },
      dismiss: vi.fn(),
      decision: {
        fullState: null,
        banners: [{ key: "trial", tone: "info", dismissible: true, days: 3 }],
      },
    };
    render(<GateBanners />, { wrapper: inApp(client) });
    await settle();
    expect(screen.getByText(/November 6, 2026/)).toBeTruthy();
  });

  it("no screen asks next-intl for one: its time zone is the server's", () => {
    const sources = (folder: string): string[] =>
      readdirSync(folder, { withFileTypes: true }).flatMap((entry) =>
        entry.isDirectory()
          ? sources(join(folder, entry.name))
          : /\.tsx?$/.test(entry.name)
            ? [join(folder, entry.name)]
            : [],
      );
    const asking = ["app", "components", "lib"]
      .flatMap(sources)
      .filter((file) => /\bformat\.(dateTime|relativeTime)\(/.test(readFileSync(file, "utf8")));
    expect(asking).toEqual([]);
  });
});

describe("signing out everywhere, when it fails", () => {
  const confirm = async () => {
    const dialog = screen.getByRole("dialog", { name: "Sign out on every device?" });
    fireEvent.change(within(dialog).getByRole("textbox"), {
      target: { value: "owner@example.test" },
    });
    const press = within(dialog).getByRole("button", { name: /everywhere/i });
    fireEvent.click(press);
    await settle();
    expect(within(dialog).getByRole("alert").textContent).not.toBe("");
    expect(press.getAttribute("aria-busy")).toBeNull();
  };

  it("is said in the menu's dialog", async () => {
    render(<AccountMenu workspaceName="Test Workspace" roleLabel="Owner" />, {
      wrapper: inApp(client),
    });
    fireEvent.click(document.querySelector("[data-account-trigger]")!);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: /everywhere/i }));
    await settle();
    await confirm();
  });

  it("is said in the account page's dialog", async () => {
    render(<AccountPage />, { wrapper: inApp(client) });
    await settle();
    fireEvent.click(document.querySelector('[data-action="sign-out-everywhere"]')!);
    await settle();
    await confirm();
  });
});
