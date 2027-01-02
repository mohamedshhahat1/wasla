/**
 * Leaving a page that holds unsaved typing. Such a page registers what asks first
 * (`askBeforeLeaving`); everything that leads somewhere from code rather than from a link - the
 * "New" menu, search, the workspace switcher - goes through `leaveFor`. A link is caught by the
 * page itself, so no screen has to know about it.
 */
type Go = () => void;
let ask: ((go: Go) => void) | null = null;

/** From now on `leaveFor` asks; the answer puts it back. */
export function askBeforeLeaving(next: (go: Go) => void): () => void {
  ask = next;
  return () => {
    if (ask === next) ask = null;
  };
}

/** Go, or let the page on screen ask first. */
export function leaveFor(go: Go): void {
  if (ask) ask(go);
  else go();
}
