import type { SyntheticEvent } from "react";

function stopWhenClosed(event: SyntheticEvent<HTMLElement>) {
  if (event.currentTarget.dataset["state"] !== "closed") return;
  event.preventDefault();
  event.stopPropagation();
}

/**
 * For every Radix Content that holds actions. A panel stays on the screen while it closes
 * (`--motion-fast`), and its buttons with it: the second click of a double click sent a customer the
 * same template twice. A press that lands on a closing panel does nothing, in a submenu too.
 */
export const noPressWhileClosing = {
  onClickCapture: stopWhenClosed,
  onSubmitCapture: stopWhenClosed,
};
