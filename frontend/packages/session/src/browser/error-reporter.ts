/** Sends browser errors to the app's own server (ARCH-17): once per distinct error, a few per page. */
import { describeError, type ClientErrorKind } from "../client-error";

export const CLIENT_ERROR_PATH = "/client-errors";

/** An error in a loop is one report, and a page that is coming apart is not a flood. */
export const MAX_REPORTS = 5;

const sent = new Set<string>();

export function reportError(error: unknown, kind: ClientErrorKind): void {
  if (typeof window === "undefined") return;
  const report = describeError(error, kind, window.location.pathname);
  const key = `${report.name}:${report.code ?? ""}:${report.digest ?? ""}:${report.frames[0] ?? ""}`;
  if (sent.size >= MAX_REPORTS || sent.has(key)) return;
  sent.add(key);
  // keepalive: the page may be on its way out. Nothing waits for it, and a failure to report an
  // error is not another error.
  void fetch(CLIENT_ERROR_PATH, {
    method: "POST",
    keepalive: true,
    credentials: "omit",
    headers: { "Content-Type": "application/json", "X-Wasla-Session": "1" },
    body: JSON.stringify(report),
  }).catch(() => undefined);
}

/**
 * A request that did not get through, in Chromium's, Firefox's and WebKit's words: a lost
 * connection, or a page left while it was loading. Not a fault in our code, and on every such
 * navigation it would be a report.
 */
const NO_ANSWER = /^(Failed to fetch|NetworkError when attempting to fetch resource|Load failed)/;

function isNoFault(reason: unknown): boolean {
  if (typeof reason !== "object" || reason === null) return false;
  const { name, message } = reason as { name?: unknown; message?: unknown };
  if (name === "AbortError") return true;
  return name === "TypeError" && typeof message === "string" && NO_ANSWER.test(message);
}

/** Errors no component caught. Returns the function that stops listening. */
export function listenForErrors(target: Window = window): () => void {
  const onError = (event: ErrorEvent) => reportError(event.error, "uncaught");
  const onRejection = (event: PromiseRejectionEvent) => {
    if (isNoFault(event.reason)) return;
    reportError(event.reason, "rejection");
  };
  target.addEventListener("error", onError);
  target.addEventListener("unhandledrejection", onRejection);
  return () => {
    target.removeEventListener("error", onError);
    target.removeEventListener("unhandledrejection", onRejection);
  };
}

/** For the unit tests: forget what was sent. */
export function resetErrorReports(): void {
  sent.clear();
}
