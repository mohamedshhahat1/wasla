/**
 * Two requests about one record on their way together: the saves of two sections, or a save and the
 * read that coming back to the tab sends. The network may deliver the older answer last; it must not
 * undo the newer one on the screen.
 */
import { hashKey, type QueryClient, type QueryKey } from "@tanstack/react-query";

/**
 * `useMutation({ scope: inTurn(key) })`: the saves of the record under `key` are sent one after
 * another. A save that waits is sent as it was pressed, so what it sends is decided at the press
 * (`mutate(body)`), never read from the screen when its turn comes.
 */
export const inTurn = (key: QueryKey): { id: string } => ({ id: hashKey(key) });

/**
 * What a save answered is shown at once. A read of the record that is already on its way may have
 * been answered before the save: it is dropped, and the record is read again.
 */
export function showSaved<T>(
  client: QueryClient,
  key: QueryKey,
  saved: T | ((shown: T | undefined) => T | undefined),
): void {
  client.setQueryData<T>(key, saved);
  if (client.isFetching({ queryKey: key, exact: true })) {
    void client.invalidateQueries({ queryKey: key, exact: true });
  }
}
