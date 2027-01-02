/**
 * When a read's failure takes the place of what it draws.
 *
 * TanStack Query says `isError` for every failure, a background one included: one refresh that did
 * not get through then put an error where the page was, and what the person had typed there was gone.
 * What is already on the screen stays; the next refresh puts it right. Two failures do replace it:
 * nothing was ever loaded, or the answer is that the record is gone (404) or no longer theirs (403).
 */
import { ApiError } from "@wasla/api-client";

interface Read {
  isError: boolean;
  error: unknown;
  data?: unknown;
}

const LOST: ReadonlySet<number> = new Set([403, 404]);

export function nothingToShow(read: Read): boolean {
  if (!read.isError) return false;
  return read.data === undefined || (read.error instanceof ApiError && LOST.has(read.error.status));
}

/** The same for a query's own result: where it is false and nothing is pending, there is data. */
export function readFailed<Q extends Read>(
  query: Q,
): query is Extract<Q, { isLoadingError: true }> {
  return nothingToShow(query);
}
