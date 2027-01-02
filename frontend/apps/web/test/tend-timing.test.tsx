// @vitest-environment jsdom
/**
 * The frame's and home's own timing: the search panel says only what was found for the words in
 * its field, the theme follows the system and the other tabs, a stage of the board counts all its
 * leads, and the gates read after a change are read after it.
 */
import type { QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { clearThemeChoice, writeThemeChoice } from "@wasla/session";

import { LeadBoard } from "../components/app/home-panels";
import { GlobalSearch } from "../components/app/search";
import { useTheme } from "../lib/use-theme";
import { HeldApi, inApp, settle } from "./held-api";
import {
  clientInAHurry,
  ID,
  LEAD,
  ownersWorkspace,
  page,
  routesFor,
  signedIn,
} from "./screens-double";

let api: HeldApi;
let client: QueryClient;
const push = vi.fn();
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));
vi.mock("next/navigation", () => {
  const router = { replace: vi.fn(), push: (href: string): void => void push(href) };
  return {
    useRouter: () => router,
    usePathname: () => "/",
    useSearchParams: () => new URLSearchParams(),
  };
});

beforeEach(() => {
  // jsdom has no layout to scroll.
  Element.prototype.scrollIntoView = () => undefined;
  push.mockReset();
  api = new HeldApi();
  client = clientInAHurry();
  context.session = signedIn(api);
  context.workspace = { ...ownersWorkspace, decision: { fullState: null, banners: [] } };
  routesFor(api);
});
afterEach(() => {
  cleanup();
  client.clear();
  vi.useRealTimers();
});

describe("search from anywhere", () => {
  const CONVERSATIONS = "GET /api/v1/conversations";
  const CONTACTS = "GET /api/v1/contacts";
  const ID2 = ID.replace(/^.{8}/, "99999999");
  const called = (name: string) => (row: { q?: unknown }) => String(row.q) === name;
  const found = (id: string, name: string) => ({
    id,
    participant: { display_name: name, handle: null },
    last_message: null,
  });
  const contact = (id: string, name: string) => ({ id, display_name: name, wa_id: null });

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api.routes[CONVERSATIONS] = ({ query }) =>
      page(called("ahmed")(query) ? [found(ID, "Ahmed One")] : []);
    api.routes[CONTACTS] = ({ query }) =>
      page(called("ahmed")(query) ? [contact(ID, "Ahmed Two"), contact(ID2, "Ahmed Three")] : []);
  });
  const field = () => screen.getByRole("combobox");
  const type = async (text: string) => {
    fireEvent.change(field(), { target: { value: text } });
    await settle();
  };
  const paused = async () => {
    await act(() => vi.advanceTimersByTimeAsync(400));
    await settle();
  };
  const open = async () => {
    render(<GlobalSearch />, { wrapper: inApp(client) });
    fireEvent.click(screen.getByRole("button", { name: /search/i }));
    await settle();
  };

  it("does not say that nothing was found before it has asked", async () => {
    api.hold(CONVERSATIONS, CONTACTS);
    await open();
    await type("zzz");
    expect(api.sent(CONVERSATIONS)).toBe(0);
    expect(screen.getByRole("status").textContent).toBe("Searching…");
    await paused();
    expect(screen.getByRole("status").textContent).toBe("Searching…");
    await api.landLatestFirst();
    expect(screen.getByRole("status").textContent).not.toBe("Searching…");
  });

  it("never offers what was found for other words", async () => {
    await open();
    await type("ahmed");
    await paused();
    expect(screen.getByText("Ahmed One")).toBeTruthy();
    await type("zzz");
    expect(screen.queryByText("Ahmed One")).toBeNull();
    fireEvent.keyDown(field(), { key: "Enter" });
    await settle();
    expect(push).not.toHaveBeenCalled();
  });

  it("keeps the chosen result when others arrive above it", async () => {
    api.hold(CONVERSATIONS);
    await open();
    await type("ahmed");
    await paused();
    fireEvent.keyDown(field(), { key: "ArrowDown" });
    const chosen = () =>
      screen.getAllByRole("option").find((row) => row.getAttribute("aria-selected") === "true");
    expect(chosen()?.textContent).toContain("Ahmed Three");
    await api.landLatestFirst();
    expect(screen.getByText("Ahmed One")).toBeTruthy();
    expect(chosen()?.textContent).toContain("Ahmed Three");
    fireEvent.keyDown(field(), { key: "Enter" });
    await settle();
    expect(push).toHaveBeenCalledWith(`/contacts/${ID2}`);
  });
});

describe("the theme", () => {
  function Shown() {
    const { dark, setting } = useTheme();
    return <p>{`${setting} ${dark ? "dark" : "light"}`}</p>;
  }
  let system: { matches: boolean; listeners: Set<() => void> };
  const own = globalThis.matchMedia;
  beforeEach(() => {
    clearThemeChoice();
    system = { matches: false, listeners: new Set() };
    globalThis.matchMedia = ((query: string) => ({
      get matches() {
        return query.includes("dark") && system.matches;
      },
      addEventListener: (_: string, listener: () => void) => system.listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => system.listeners.delete(listener),
    })) as unknown as typeof globalThis.matchMedia;
  });
  afterEach(() => {
    globalThis.matchMedia = own;
    clearThemeChoice();
    delete document.documentElement.dataset["theme"];
  });

  it("follows the system while nothing was chosen", () => {
    render(<Shown />);
    expect(screen.getByText("system light")).toBeTruthy();
    system.matches = true;
    act(() => system.listeners.forEach((listener) => listener()));
    expect(screen.getByText("system dark")).toBeTruthy();
  });

  it("follows a choice made in another tab", () => {
    render(<Shown />);
    writeThemeChoice("dark");
    delete document.documentElement.dataset["theme"];
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: "wasla.theme", newValue: "dark" }));
    });
    expect(screen.getByText("dark dark")).toBeTruthy();
    expect(document.documentElement.dataset["theme"]).toBe("dark");
  });
});

describe("the leads by stage", () => {
  const stage = (of: number) => {
    api.routes["GET /api/v1/leads"] = ({ query }) =>
      (query["status"] as string[])[0] === "new"
        ? page(
            Array.from({ length: 4 }, (_, row) => ({ ...LEAD, id: `${row}`, name: `Lead ${row}` })),
            "next",
          )
        : page([]);
    api.routes["GET /api/v1/leads/statistics"] = () => ({
      total: of,
      open_leads: of,
      unassigned: 0,
      by_status: { new: of },
    });
  };
  const column = () => within(screen.getByTestId("home-board")).getByText("New").parentElement!;

  it("counts all of them for an administrator, not the four it shows", async () => {
    stage(37);
    render(<LeadBoard />, { wrapper: inApp(client) });
    await settle();
    expect(column().textContent).toContain("37");
    expect(column().textContent).not.toContain("4+");
  });

  it("asks nothing a member may not read, and says there are more", async () => {
    stage(37);
    context.workspace = { ...(context.workspace as object), role: "member" };
    render(<LeadBoard />, { wrapper: inApp(client) });
    await settle();
    expect(column().textContent).toContain("4+");
    expect(api.sent("GET /api/v1/leads/statistics")).toBe(0);
  });
});
