import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  listenForErrors,
  MAX_REPORTS,
  reportError,
  resetErrorReports,
} from "../src/browser/error-reporter";
import { describeError, readReport, routeShape } from "../src/client-error";
import { clientErrorRoute } from "../src/server/client-error-route";

const APP = "https://app.example.test";

function failure(message: string, extra: Record<string, unknown> = {}): Error {
  const error = new TypeError(message);
  error.stack = `TypeError: ${message}\n    at x (${APP}/_next/static/chunks/12-ab.js:1:234)\n    at y (${APP}/other.js:9:9)`;
  return Object.assign(error, extra);
}

describe("what a report holds (ARCH-17)", () => {
  it("has the class, the place and the ids, and never the message", () => {
    const report = describeError(
      failure("cannot read Ahmed 01001234567", { code: "conflict", requestId: "ab12" }),
      "page",
      "/inbox/0b9f3c4e-1a2b-4c3d-8e9f-001122334455",
    );
    expect(report).toEqual({
      kind: "page",
      name: "TypeError",
      path: "/inbox/:id",
      digest: null,
      code: "conflict",
      requestId: "ab12",
      frames: ["/_next/static/chunks/12-ab.js:1:234"],
    });
    expect(JSON.stringify(report)).not.toContain("Ahmed");
  });
  it("keeps words of a path and nothing else, and no query", () => {
    expect(routeShape("/reset-password?token=secret")).toBe("/reset-password");
    expect(routeShape("/w/Acme2/customers/42#x")).toBe("/w/:id/customers/:id");
    expect(routeShape("/")).toBe("/");
  });
  it("describes something thrown that is not an error", () => {
    expect(describeError("a string", "rejection", "/").name).toBe("Unknown");
    expect(describeError(null, "rejection", "/").frames).toEqual([]);
  });
});

describe("the sender", () => {
  const send = vi.fn(() => Promise.resolve(new Response(null, { status: 204 })));
  const listeners = new Map<string, (event: unknown) => void>();
  const target = {
    location: { pathname: "/inbox" },
    addEventListener: (name: string, run: (event: unknown) => void) => listeners.set(name, run),
    removeEventListener: (name: string) => listeners.delete(name),
  } as unknown as Window;

  beforeEach(() => {
    resetErrorReports();
    send.mockClear();
    vi.stubGlobal("fetch", send);
    vi.stubGlobal("window", target);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("sends an error once, and stops after a few", () => {
    reportError(failure("one"), "page");
    reportError(failure("two"), "page");
    expect(send).toHaveBeenCalledTimes(1);
    for (let index = 0; index < 20; index += 1) {
      reportError(failure("x", { code: `code-${index}` }), "page");
    }
    expect(send).toHaveBeenCalledTimes(MAX_REPORTS);
  });
  it("hears uncaught errors and rejections, but not a request that got no answer", () => {
    const stop = listenForErrors(target);
    listeners.get("unhandledrejection")!({ reason: new DOMException("x", "AbortError") });
    for (const words of [
      "Failed to fetch",
      "NetworkError when attempting to fetch resource.",
      "Load failed",
    ]) {
      listeners.get("unhandledrejection")!({ reason: new TypeError(words) });
    }
    expect(send).not.toHaveBeenCalled();
    listeners.get("unhandledrejection")!({ reason: failure("r", { code: "r" }) });
    listeners.get("error")!({ error: failure("e", { code: "e" }) });
    expect(send).toHaveBeenCalledTimes(2);
    stop();
    expect(listeners.size).toBe(0);
  });
  it("a report that cannot be sent is not another error", async () => {
    send.mockRejectedValueOnce(new Error("offline"));
    expect(() => reportError(failure("x"), "page")).not.toThrow();
    await Promise.resolve();
  });
});

describe("the receiver", () => {
  const lines: string[] = [];
  const route = clientErrorRoute({
    app: "web",
    appOrigin: () => APP,
    log: (line) => lines.push(line),
  });
  const post = (body: unknown, headers: Record<string, string> = {}) =>
    route(
      new Request(`${APP}/client-errors`, {
        method: "POST",
        headers: {
          Origin: APP,
          "Content-Type": "application/json",
          "X-Wasla-Session": "1",
          ...headers,
        },
        body: JSON.stringify(body),
      }),
    );
  beforeEach(() => {
    lines.length = 0;
  });

  it("writes one line with the known fields only", async () => {
    const report = describeError(failure("secret words"), "uncaught", "/inbox");
    const answer = await post({ ...report, message: "secret words", email: "a@b.test" });
    expect(answer.status).toBe(204);
    expect(lines).toHaveLength(1);
    expect(JSON.parse(lines[0]!)).toEqual({
      event: "frontend.client_error",
      app: "web",
      ...report,
    });
  });
  it("refuses another origin, and logs nothing that is not a report", async () => {
    expect((await post({}, { Origin: "https://evil.test" })).status).toBe(403);
    expect((await post({ kind: "page", name: "bad name\n{}", path: "/" })).status).toBe(204);
    expect((await post({ kind: "other", name: "TypeError", path: "/" })).status).toBe(204);
    expect((await post("x".repeat(20_000))).status).toBe(413);
    expect(lines).toEqual([]);
  });
  it("cleans fields a forged report filled in", () => {
    expect(
      readReport({
        kind: "page",
        name: "TypeError",
        path: "/inbox/Ahmed Ali?token=1",
        requestId: "a b",
        frames: ["not a frame", "/_next/static/a.js:1:2"],
      }),
    ).toMatchObject({ path: "/inbox/:id", requestId: null, frames: ["/_next/static/a.js:1:2"] });
  });
});
