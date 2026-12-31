/**
 * The app's query client: TanStack Query with one rule added.
 *
 * Something can change while a screen reads it for the first time. With nothing to show yet,
 * TanStack Query joins an invalidation to the read already on its way; that read may have been
 * answered before the change, and its answer then counts as fresh - the change is not shown until
 * something else happens (EJ-11's onboarding page, and home, the inbox and the unread total alike).
 * Here the invalidation holds: when the first read has landed, it is read once more. The screen is
 * drawn as early as before, and however many changes came meanwhile, there is one more read.
 */
import {
  QueryClient,
  type InvalidateOptions,
  type InvalidateQueryFilters,
  type Query,
  type QueryKey,
} from "@tanstack/react-query";

class AppQueryClient extends QueryClient {
  /** First reads that a second one follows. */
  #followed = new WeakMap<Query, Promise<void>>();

  override invalidateQueries<TTaggedQueryKey extends QueryKey = QueryKey>(
    filters?: InvalidateQueryFilters<TTaggedQueryKey>,
    options?: InvalidateOptions,
  ): Promise<void> {
    const firstReads = this.getQueryCache()
      .findAll(filters)
      .filter(({ state }) => state.data === undefined && state.fetchStatus === "fetching");
    const invalidated = super.invalidateQueries(filters, options);
    if (!firstReads.length) return invalidated;
    return Promise.all([invalidated, ...firstReads.map((query) => this.#readOnceMore(query))]).then(
      () => undefined,
    );
  }

  #readOnceMore(query: Query): Promise<void> {
    const followed = this.#followed.get(query);
    if (followed) return followed;
    // Joins the read on its way; it settles once that answer is in the cache.
    const read = query.fetch(undefined, { cancelRefetch: false }).then(
      () => {
        this.#followed.delete(query);
        return super.invalidateQueries({ queryKey: query.queryKey, exact: true });
      },
      () => {
        // The first read failed: the screen says so and offers to try again.
        this.#followed.delete(query);
      },
    );
    this.#followed.set(query, read);
    return read;
  }
}

export function createQueryClient(): QueryClient {
  return new AppQueryClient({
    defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
  });
}
