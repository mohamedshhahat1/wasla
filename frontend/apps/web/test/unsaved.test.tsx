// @vitest-environment jsdom
/** What a person typed and has not saved is asked about before it is lost, whichever way they leave. */
import type { QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { AgentDetail } from "../components/ai/agent-detail";
import { NewMenu } from "../components/app/new-menu";
import { LeadDetail } from "../components/customers/lead-detail";
import { leaveFor } from "../lib/leave";
import { HeldApi, inApp, settle } from "./held-api";
import {
  button,
  clientInAHurry,
  field,
  ID,
  ownersWorkspace,
  page,
  routesFor,
  signedIn,
  type,
} from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const push = vi.fn();
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: (href: string): void => void push(href) };
  const search = new URLSearchParams();
  return { useRouter: () => router, usePathname: () => "/", useSearchParams: () => search };
});

beforeEach(() => {
  push.mockReset();
  api = new HeldApi();
  client = clientInAHurry();
  context.session = signedIn(api);
  context.workspace = ownersWorkspace;
  routesFor(api);
});
afterEach(() => {
  cleanup();
  client.clear();
});

const goToKnowledge = async () => {
  fireEvent(
    document.querySelector("[data-new-menu]")!,
    new MouseEvent("pointerdown", { bubbles: true, button: 0 }),
  );
  fireEvent.click(await screen.findByRole("menuitem", { name: /knowledge/i }));
  await settle();
};

it("an agent being edited is asked about when the New menu leads away", async () => {
  const shown = render(
    <>
      <NewMenu />
      <AgentDetail id={ID} />
    </>,
    { wrapper: inApp(client) },
  );
  await settle();
  await goToKnowledge();
  expect(push).toHaveBeenCalledTimes(1);

  type("name", "Another name");
  await goToKnowledge();
  expect(push).toHaveBeenCalledTimes(1);
  fireEvent.click(button("Cancel", screen.getByRole("dialog")));
  await settle();
  expect(field("name").value).toBe("Another name");

  await goToKnowledge();
  const sure = within(screen.getByRole("dialog")).getAllByRole("button");
  fireEvent.click(sure.find((one) => one.textContent && one.textContent !== "Cancel")!);
  await act(() => new Promise((done) => setTimeout(done, 5)));
  expect(push).toHaveBeenCalledTimes(2);
  expect(push).toHaveBeenLastCalledWith("/knowledge");

  // The page is gone: nothing asks any more.
  shown.unmount();
  const go = vi.fn();
  leaveFor(go);
  expect(go).toHaveBeenCalledOnce();
});

it("a note begun while the last one is being sent stays", async () => {
  const ADD = "POST /api/v1/leads/{lead_id}/notes";
  api.routes["GET /api/v1/leads/{lead_id}/notes"] = () => page([]);
  api.routes[ADD] = () => ({ id: "n1", body: "First", author_kind: "user", author_id: null });
  api.hold(ADD);
  render(<LeadDetail id={ID} />, { wrapper: inApp(client) });
  await settle();
  const note = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Add a note" });
  const write = (value: string) => fireEvent.change(note(), { target: { value } });
  write("First ");
  fireEvent.click(button("Add note"));
  await settle();
  write("Second");
  await api.land("first", ADD);
  expect(note().value).toBe("Second");

  fireEvent.click(button("Add note"));
  await settle();
  await api.land("first", ADD);
  expect(note().value).toBe("");
});
