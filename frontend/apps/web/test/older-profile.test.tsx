// @vitest-environment jsdom
/**
 * The signed-in person's profile is read when the page opens and again after a change to it. Both
 * reads can be on their way together; the one asked for last decides, also when it lands first.
 */
import { QueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { SessionProvider, useSession } from "../components/session-provider";
import { HeldApi, inApp, settle } from "./held-api";

const ME = "GET /api/v1/auth/me";
const held: { api: HeldApi } = { api: new HeldApi() };
vi.mock("../lib/session/web-session", () => ({
  WebSession: class {
    status = "signed-in";
    holder = { state: {}, version: 1, generation: 1 };
    workspace = null;
    api = held.api.client;
    subscribe = () => () => undefined;
    restore = () => Promise.resolve();
    close = () => undefined;
  },
}));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: vi.fn() };
  return { useRouter: () => router, usePathname: () => "/" };
});

function Name() {
  const { profile, reloadProfile } = useSession();
  return <button onClick={() => void reloadProfile()}>{profile?.full_name ?? "nobody yet"}</button>;
}

let name: string;
beforeEach(async () => {
  held.api = new HeldApi();
  name = "Before";
  held.api.routes[ME] = () => ({ full_name: name });
  held.api.hold(ME);
  const App = inApp(new QueryClient());
  render(
    <App>
      <SessionProvider>
        <Name />
      </SessionProvider>
    </App>,
  );
  await settle();
});
afterEach(() => cleanup());

const button = () => screen.getByRole("button");

it("keeps the name read after a change, though the page's own read lands after it", async () => {
  name = "After";
  fireEvent.click(button());
  await settle();
  await held.api.landLatestFirst();
  expect(held.api.sent(ME)).toBe(2);
  expect(button().textContent).toBe("After");
});

it("shows the first answer meanwhile when they land in order", async () => {
  name = "After";
  fireEvent.click(button());
  await settle();
  await held.api.land("first");
  expect(button().textContent).toBe("Before");
  await held.api.land("first");
  expect(button().textContent).toBe("After");
});
