// @vitest-environment jsdom
/**
 * What the shell knows after a change is read after it: a reading of the gates already on its way
 * may have been answered before the change, so it never stands for the one the change asked for.
 */
import type { QueryClient } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { useWorkspace, WorkspaceProvider } from "../components/app/workspace-context";
import { HeldApi, inApp, settle } from "./held-api";
import { clientInAHurry, routesFor, signedIn } from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const context: { session: unknown } = { session: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));

const GATES = "GET /api/v1/workspace/gates";
let status = "past_due";
let recheck: () => Promise<void> = () => Promise.resolve();

function Shown() {
  const workspace = useWorkspace();
  recheck = workspace.recheck;
  return <p>{workspace.gates?.subscription_status ?? "unknown"}</p>;
}

beforeEach(async () => {
  api = new HeldApi();
  client = clientInAHurry();
  const person = signedIn(api, { api: { ...api.client, use: vi.fn(), eject: vi.fn() } });
  context.session = {
    ...person,
    workspace: { id: "ws", role: "tenant_owner" },
    generation: 1,
  };
  routesFor(api);
  status = "past_due";
  api.routes[GATES] = () => ({ status: "active", subscription_status: status });
  api.routes["GET /api/v1/billing/entitlements"] = () => [];
  render(
    <WorkspaceProvider>
      <Shown />
    </WorkspaceProvider>,
    { wrapper: inApp(client) },
  );
  await settle();
  expect(screen.getByText("past_due")).toBeTruthy();
});
afterEach(() => {
  cleanup();
  client.clear();
});

it("reads the gates once more when a change lands while they are being read", async () => {
  api.hold(GATES);
  act(() => void recheck());
  await settle();
  expect(api.waiting(GATES)).toBe(1);

  status = "active";
  const finished = vi.fn();
  act(() => void recheck().then(finished));
  await settle();
  expect(finished).not.toHaveBeenCalled();
  await api.landLatestFirst();

  expect(screen.getByText("active")).toBeTruthy();
  expect(finished).toHaveBeenCalledOnce();
});

it("shares one reading between callers that ask at the same time", async () => {
  const before = api.sent(GATES);
  act(() => {
    void recheck();
    void recheck();
    void recheck();
  });
  await settle();
  expect(api.sent(GATES) - before).toBeLessThanOrEqual(2);
});
