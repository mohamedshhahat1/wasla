// @vitest-environment jsdom
/**
 * A customer's photo or voice note is shown once it is ready. Its message comes first, while the
 * file is still being prepared, and no update says when that is done: the open conversation asks
 * again until it is. It used to say "Preparing media…" until the person left and came back (IJ-04,
 * Firefox, on a busy machine).
 */
import { QueryClient } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { handleFrame } from "../lib/stream-handlers";
import { ConversationDouble, frame, OpenConversation, words } from "./conversation-double";
import { HeldApi, inApp, Refusal, settle } from "./held-api";

const scope = { workspaceId: "ws", sessionGeneration: 1 };
const { messages: MESSAGES } = ConversationDouble.requests;

let api: HeldApi;
let client: QueryClient;
let conversation: ConversationDouble;
const context: { session: unknown; workspace: unknown } = { session: null, workspace: null };
vi.mock("../components/session-provider", () => ({ useSession: () => context.session }));
vi.mock("../components/app/workspace-context", () => ({ useWorkspace: () => context.workspace }));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  api = new HeldApi();
  client = new QueryClient();
  conversation = new ConversationDouble(api);
  context.session = { session: { api: api.client } };
  context.workspace = { workspaceId: "ws", scope, liveState: { kind: "open" } };
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const open = async () => {
  render(<OpenConversation />, { wrapper: inApp(client) });
  await settle();
};
const later = async (seconds: number) => {
  await act(() => vi.advanceTimersByTimeAsync(seconds * 1000));
  await settle();
};
/** What the newest message carries, from now on. */
const carries = (status: string, transcript_status: string, more: object = {}) => {
  const file = { id: "file", kind: "audio", is_voice: true, position: 0, caption: null };
  conversation.messages[0]!.media = [{ ...file, status, transcript_status, ...more }];
};

describe("a file that is still being prepared", () => {
  it("is shown when it is ready, then what it says; then nothing more is asked", async () => {
    carries("pending", "pending");
    await open();
    expect(screen.getByText("Preparing media…")).toBeTruthy();

    carries("available", "pending");
    await later(3);
    expect(screen.getByRole("button", { name: "Play voice message" })).toBeTruthy();
    expect(screen.getByText("Transcribing…")).toBeTruthy();

    carries("available", "ready", { transcript: "Where is my order?" });
    await later(3);
    expect(screen.getByText("Where is my order?")).toBeTruthy();

    const asked = api.sent(MESSAGES);
    await later(60);
    expect(api.sent(MESSAGES)).toBe(asked);
  });

  it("is asked for less and less often, and not from a hidden tab", async () => {
    carries("pending", "pending");
    await open();
    const first = api.sent(MESSAGES);
    // After 3, 7.5, 14, 24, 39 and 54 seconds.
    await later(60);
    expect(api.sent(MESSAGES) - first).toBe(6);

    const shown = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    const asked = api.sent(MESSAGES);
    await later(60);
    expect(api.sent(MESSAGES)).toBe(asked);
    shown.mockRestore();
  });

  it("is not waited for when only a photo's description is missing: it is not shown", async () => {
    carries("available", "pending", { kind: "image", is_voice: false, byte_size: 9_000_000 });
    await open();
    expect(screen.getByRole("button", { name: "Load image" })).toBeTruthy();
    const asked = api.sent(MESSAGES);
    await later(60);
    expect(api.sent(MESSAGES)).toBe(asked);
  });
});

it("an open conversation stays on screen when reading it again fails", async () => {
  await open();
  api.routes[MESSAGES] = () => new Refusal(503, "unavailable");
  handleFrame(frame("message.revised"), { queryClient: client, scope });
  // With what TanStack Query tries again by itself: after 1, 3 and 7 seconds.
  await later(10);
  expect(api.sent(MESSAGES)).toBeGreaterThan(1);
  expect(words()).toEqual(["Words of m3", "Words of m4"]);
});
