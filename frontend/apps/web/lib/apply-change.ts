/**
 * A change written straight into the cache - a delivery tick, a message that came or was sent -
 * while a read of the same data is on its way. That read replaces the data when it lands, and it may
 * have been answered before the change: the tick went back, the message disappeared. So the change
 * is applied now, and once more when the read has landed; no request is added.
 */
import type { QueryClient, QueryKey } from "@tanstack/react-query";

/** `change` may run twice, and on data that already has it: it must then change nothing. */
export function applyChange<T>(client: QueryClient, key: QueryKey, change: (shown: T) => T): void {
  const apply = () => {
    client.setQueryData<T>(key, (shown) => (shown === undefined ? shown : change(shown)));
  };
  apply();
  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  if (query?.state.fetchStatus !== "fetching") return;
  // Joins the read on its way; it settles once that answer is in the cache.
  query.fetch(undefined, { cancelRefetch: false }).then(apply, () => undefined);
}
