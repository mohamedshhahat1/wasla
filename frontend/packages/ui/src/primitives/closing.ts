import type { SyntheticEvent } from "react";

function stopWhenClosed(event: SyntheticEvent<HTMLElement>) {
  if (event.currentTarget.dataset["state"] !== "closed") return;
  event.preventDefault();
  event.stopPropagation();
}

/**
 * For every Radix Content that holds actions. A panel stays on the screen while it closes
 * (`--motion-fast`), and its buttons with it: the second click of a double click sent a customer the
 * same template twice. A press that lands on a closing panel does nothing, in a submenu too. Nor
 * does the pointer passing over it: an option under the pointer takes the focus, and it took it from
 * the field the user had moved on to.
 */
export const noPressWhileClosing = {
  onClickCapture: stopWhenClosed,
  onSubmitCapture: stopWhenClosed,
  onPointerMoveCapture: stopWhenClosed,
};

/**
 * `onCloseAutoFocus` for every panel that gives the focus back to what opened it. That happens once
 * the panel is gone, `--motion-fast` after the choice: whoever moved on to another field by then lost
 * the focus to the opener, and what they typed with it (a lead's note, right after its owner was
 * chosen). A focus that is already somewhere stays there; only one left on nothing is given back.
 */
export function keepFocusTaken(event: Event): void {
  const active = document.activeElement;
  if (active && active !== document.body) event.preventDefault();
}
