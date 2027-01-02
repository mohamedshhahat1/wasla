/**
 * An API double for the timing tests. Where order matters it behaves like the real one: a request is
 * answered from what is stored at the moment it is sent, and the test decides when that answer
 * reaches the page. So a test can let a newer answer land before an older one, without a clock.
 */
import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";

import { messagesFor } from "@wasla/i18n";

type Init = Record<string, unknown> | undefined;
type Route = (init: {
  body: Record<string, unknown>;
  path: Record<string, string>;
  query: Record<string, unknown>;
}) => unknown;
type Answer = { data?: unknown; error?: unknown; response: Response };

/** What a route returns to refuse a request. */
export class Refusal {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly details: Record<string, unknown> | null = null,
  ) {}
}

export class HeldApi {
  /** Every request in the order it was sent, as "POST /api/v1/...". */
  calls: string[] = [];
  routes: Record<string, Route> = {};
  #flights: Array<{ name: string; land: () => void }> = [];
  #held = new Set<string>();

  readonly client = {
    GET: (path: string, init?: Init) => this.#answer("GET", path, init),
    POST: (path: string, init?: Init) => this.#answer("POST", path, init),
    PATCH: (path: string, init?: Init) => this.#answer("PATCH", path, init),
    PUT: (path: string, init?: Init) => this.#answer("PUT", path, init),
    DELETE: (path: string, init?: Init) => this.#answer("DELETE", path, init),
  };

  /** From now on the answers to these requests wait for the test. */
  hold(...names: string[]): void {
    for (const name of names) this.#held.add(name);
  }

  /** From now on these requests are answered at once; answers already waiting still wait. */
  free(...names: string[]): void {
    for (const name of names) this.#held.delete(name);
  }

  sent(name: string): number {
    return this.calls.filter((call) => call === name).length;
  }

  waiting(name?: string): number {
    return this.#flights.filter((flight) => !name || flight.name === name).length;
  }

  /** Lets one waiting answer reach the page: the one asked for first, or last. */
  async land(which: "first" | "last" = "first", name?: string): Promise<void> {
    const waiting = this.#flights.filter((flight) => !name || flight.name === name);
    const flight = which === "first" ? waiting[0] : waiting[waiting.length - 1];
    if (!flight) throw new Error(`no answer is waiting${name ? ` for ${name}` : ""}`);
    this.#flights = this.#flights.filter((other) => other !== flight);
    flight.land();
    await settle();
  }

  /** Every answer lands, those asked for last first, until nothing is on its way. */
  async landLatestFirst(): Promise<void> {
    for (let left = 30; this.#flights.length > 0; left -= 1) {
      if (left === 0) throw new Error("requests keep being sent");
      await this.land("last");
    }
  }

  #answer(method: string, path: string, init: Init): Promise<Answer> {
    const name = `${method} ${path}`;
    this.calls.push(name);
    const route = this.routes[name];
    const params = init?.["params"] as
      { path?: Record<string, string>; query?: Record<string, unknown> } | undefined;
    const value = route
      ? route({
          body: (init?.["body"] as Record<string, unknown> | undefined) ?? {},
          path: params?.path ?? {},
          query: params?.query ?? {},
        })
      : new Refusal(404, "not_found");
    const answer: Answer =
      value instanceof Refusal
        ? {
            error: { error: { code: value.code, message: "x", details: value.details } },
            response: new Response("{}", { status: value.status }),
          }
        : { data: structuredClone(value), response: new Response("{}", { status: 200 }) };
    if (!this.#held.has(name)) return Promise.resolve(answer);
    return new Promise((resolve) => {
      this.#flights.push({ name, land: () => resolve(answer) });
    });
  }
}

/**
 * Waits until the page has done all it was going to do by itself - renders, effects, next requests:
 * until nothing on the screen has changed for six turns of the event loop. Turns and not a time: on
 * a busy machine every turn takes longer, and the page's own timers still run before the next one.
 */
export async function settle(): Promise<void> {
  let shown: string | null = null;
  for (let quiet = 0; quiet < 6; quiet += 1) {
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 4)));
    if (document.body.innerHTML === shown) continue;
    shown = document.body.innerHTML;
    quiet = -1;
  }
}

/** Only what follows a press at once - no timer has run, as on a page too busy to run one. */
export const atOnce = () =>
  act(async () => {
    for (let turn = 0; turn < 20; turn += 1) await Promise.resolve();
  });

export function inApp(client: QueryClient) {
  return function App({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <NextIntlClientProvider locale="en" messages={messagesFor("en")} timeZone="UTC">
          {children}
        </NextIntlClientProvider>
      </QueryClientProvider>
    );
  };
}

/** jsdom has neither; Radix measures with the first, the composer asks the second for touch. */
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;
globalThis.matchMedia ??= () =>
  ({
    matches: false,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }) as unknown as MediaQueryList;
