/**
 * "Load more" beside a refresh of the same list. TanStack Query runs one of the two: asking for the
 * next page drops a refresh already on its way, and what it was sent to show - the note just added -
 * is not shown; a refresh that starts while the page loads drops the page. Here the press joins the
 * refresh (IL-04, FEF-42), and a list that comes back without its next page is asked once more.
 */
import { NEXT_PAGE_KEEPS_REFETCH } from "./inbox/live";

interface ListAnswer {
  data?: { pages: readonly unknown[] } | undefined;
  isError: boolean;
  hasNextPage: boolean;
}

export interface PagedList extends Pick<ListAnswer, "data"> {
  fetchNextPage: (options: typeof NEXT_PAGE_KEEPS_REFETCH) => Promise<ListAnswer>;
}

/** `beforeAsking` runs right before each request, for what is measured on the page as it is then. */
export async function loadMore(list: PagedList, beforeAsking?: () => void): Promise<void> {
  const shown = list.data?.pages.length ?? 0;
  beforeAsking?.();
  const answer = await list.fetchNextPage(NEXT_PAGE_KEEPS_REFETCH);
  const loaded = answer.data?.pages.length ?? 0;
  if (answer.isError || !answer.hasNextPage || loaded > shown) return;
  beforeAsking?.();
  await list.fetchNextPage(NEXT_PAGE_KEEPS_REFETCH);
}
