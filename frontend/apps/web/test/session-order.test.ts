/**
 * A page that opens asks whether there is a session, and a sign-in on that page does not wait for the
 * answer. "No session" used to arrive after the sign-in and undo it: the person came back from Google
 * signed in, and landed on the log-in page (frontend.yml 53158620153, WebKit).
 *
 * The session tier here behaves like the real one: a request is judged by the cookie it is sent with,
 * and the test decides when its answer arrives.
 */
import { describe, expect, it } from "vitest";

import type { ChannelLike, LockManagerLike } from "@wasla/session";

import { WebSession } from "../lib/session/web-session";

const channel: ChannelLike = {
  postMessage: () => undefined,
  addEventListener: () => undefined,
  removeEventListener: () => undefined,
  close: () => undefined,
};

/** The browser's locks: one holder of a name at a time, the others in the order they asked. */
function browserLocks(): LockManagerLike {
  const last = new Map<string, Promise<unknown>>();
  return {
    request: <T>(name: string, callback: () => Promise<T>) => {
      const turn = (last.get(name) ?? Promise.resolve()).then(callback);
      last.set(
        name,
        turn.catch(() => undefined),
      );
      return turn;
    },
  };
}

const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

function tier() {
  const sent: string[] = [];
  const flights: Array<{ verb: string; land: () => void }> = [];
  // Left over from a session that has ended, as in any browser used yesterday.
  let cookie: string | null = "ended";
  let issued = 0;
  const fetch = (input: RequestInfo | URL) => {
    const verb = (input as string).replace("/session/", "");
    sent.push(verb);
    const refused = verb === "refresh" && (cookie === null || cookie === "ended");
    issued += 1;
    const token = `token-${verb}-${issued}`;
    const answer = refused
      ? { status: 401, body: { error: { code: "unauthenticated", message: "x" } } }
      : { status: 200, body: { access_token: token, expires_in: 600, active_workspace: null } };
    return new Promise<Response>((resolve) => {
      flights.push({
        verb,
        land: () => {
          // What the routes' Set-Cookie does when the answer arrives.
          cookie = refused ? null : token;
          resolve(
            new Response(JSON.stringify(answer.body), {
              status: answer.status,
              headers: { "Content-Type": "application/json" },
            }),
          );
        },
      });
    });
  };
  return {
    sent,
    fetch,
    cookie: () => cookie,
    async land(verb: string) {
      const flight = flights.find((one) => one.verb === verb);
      if (!flight) return;
      flights.splice(flights.indexOf(flight), 1);
      flight.land();
      await settle();
    },
  };
}

const signIns: Array<[string, string, (session: WebSession) => Promise<unknown>]> = [
  ["Google", "google/callback", (session) => session.googleCallback("code", "state")],
  ["a password", "login", (session) => session.login("owner@example.test", "secret")],
  ["a new account", "register-login", (session) => session.registerLogin({ email: "x" })],
];

describe("a sign-in beside the page's own question whether there is a session", () => {
  function opened() {
    const server = tier();
    const session = new WebSession({
      apiOrigin: "http://api.test",
      locks: browserLocks(),
      channel,
      delay: () => Promise.resolve(),
      fetch: server.fetch,
    });
    return { server, session };
  }

  it.each(signIns)(
    "%s: started first, the question does not undo it",
    async (_what, verb, signIn) => {
      const { server, session } = opened();
      const done = signIn(session);
      await settle();
      const restored = session.restore();
      await settle();
      await server.land(verb);
      await server.land("refresh");
      await Promise.all([done, restored]);
      expect(session.status).toBe("signed-in");
      expect(session.holder.state?.accessToken).toContain(verb);
      expect(server.cookie()).toContain(verb);
      // The question is not sent at all: its answer is already known.
      expect(server.sent).toEqual([verb]);
    },
  );

  it.each(signIns)(
    "%s: started while the question is on its way, it waits for the answer",
    async (_what, verb, signIn) => {
      const { server, session } = opened();
      const restored = session.restore();
      await settle();
      const done = signIn(session);
      await settle();
      // Were both on their way, this is the order that undid the sign-in.
      await server.land(verb);
      await server.land("refresh");
      await server.land(verb);
      await Promise.all([done, restored]);
      expect(session.status).toBe("signed-in");
      expect(session.holder.state?.accessToken).toContain(verb);
      expect(server.cookie()).toContain(verb);
    },
  );

  it("a refused sign-in lets the next one through", async () => {
    const { server, session } = opened();
    const refused = session.openAnotherWorkspace().catch((error: unknown) => error);
    await settle();
    await server.land("refresh");
    expect(await refused).toBeInstanceOf(Error);
    const done = session.login("owner@example.test", "secret");
    await settle();
    await server.land("login");
    await done;
    expect(session.status).toBe("signed-in");
  });
});
