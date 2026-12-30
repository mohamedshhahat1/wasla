/**
 * What a browser error report holds (ARCH-17), for the sender and the receiver alike: the kind of
 * error and where it happened, never what it said. An error's message can carry a customer's words
 * or a name, so it is not sent, and the receiver drops any field that is not on this list.
 */
export const CLIENT_ERROR_KINDS = ["page", "layout", "uncaught", "rejection"] as const;
export type ClientErrorKind = (typeof CLIENT_ERROR_KINDS)[number];

export interface ClientErrorReport {
  kind: ClientErrorKind;
  /** The error's class, e.g. TypeError. */
  name: string;
  /** The page's path with ids replaced and no query: a query can hold a token. */
  path: string;
  /** Next.js's digest of a server error, which its own log line carries. */
  digest: string | null;
  /** The API's error code and request id, when the error came from an API answer. */
  code: string | null;
  requestId: string | null;
  /** Positions in our own scripts, nearest first. */
  frames: string[];
}

export const MAX_FRAMES = 8;

const NAME = /^[A-Za-z][\w.]{0,59}$/;
const TOKEN = /^[\w.@-]{1,80}$/;
const FRAME = /^\/_next\/static\/[\w./()[\]%~-]{1,200}:\d{1,7}:\d{1,7}$/;
const FRAMES = /\/_next\/static\/[\w./()[\]%~-]{1,200}?\.js:\d{1,7}:\d{1,7}/g;
/** A segment that is a word of ours; anything else (an id, a slug, a token) becomes ":id". */
const ROUTE_WORD = /^[a-z][a-z-]{0,39}$/;

function matching(value: unknown, pattern: RegExp): string | null {
  return typeof value === "string" && pattern.test(value) ? value : null;
}

export function routeShape(pathname: string): string {
  const segments = pathname.split(/[?#]/)[0]!.split("/").filter(Boolean).slice(0, 8);
  return "/" + segments.map((part) => (ROUTE_WORD.test(part) ? part : ":id")).join("/");
}

function field(error: unknown, name: string): unknown {
  return typeof error === "object" && error !== null
    ? (error as Record<string, unknown>)[name]
    : undefined;
}

export function describeError(
  error: unknown,
  kind: ClientErrorKind,
  pathname: string,
): ClientErrorReport {
  const stack = field(error, "stack");
  return {
    kind,
    name: matching(field(error, "name"), NAME) ?? "Unknown",
    path: routeShape(pathname),
    digest: matching(field(error, "digest"), TOKEN),
    code: matching(field(error, "code"), TOKEN),
    requestId: matching(field(error, "requestId"), TOKEN),
    frames: typeof stack === "string" ? (stack.match(FRAMES) ?? []).slice(0, MAX_FRAMES) : [],
  };
}

/** The receiver's half: the same shape from an untrusted body, or null. */
export function readReport(body: Record<string, unknown>): ClientErrorReport | null {
  const kind = CLIENT_ERROR_KINDS.find((known) => known === body["kind"]);
  const name = matching(body["name"], NAME);
  if (!kind || !name || typeof body["path"] !== "string") return null;
  const frames = Array.isArray(body["frames"]) ? body["frames"] : [];
  return {
    kind,
    name,
    path: routeShape(body["path"].slice(0, 400)),
    digest: matching(body["digest"], TOKEN),
    code: matching(body["code"], TOKEN),
    requestId: matching(body["requestId"], TOKEN),
    frames: frames
      .slice(0, MAX_FRAMES)
      .filter((frame): frame is string => matching(frame, FRAME) !== null),
  };
}
