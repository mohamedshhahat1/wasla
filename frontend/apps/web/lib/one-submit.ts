import { useCallback, useRef, useState } from "react";

/**
 * A form that leads to another page is sent once. react-hook-form counts a submit as over when the
 * answer is in, and the page is still there until the next one is drawn: a second press in between
 * sent the form again, with a code or a link that had just been used. `send` answers true when the
 * page is being left; the form then stays busy. Busy from the press itself, not from the next render.
 */
export function useOneSubmit(): {
  busy: boolean;
  once: (send: () => Promise<boolean>) => Promise<void>;
} {
  const running = useRef(false);
  const [busy, setBusy] = useState(false);
  const once = useCallback(async (send: () => Promise<boolean>) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    let leaving = false;
    try {
      leaving = await send();
    } finally {
      if (!leaving) {
        running.current = false;
        setBusy(false);
      }
    }
  }, []);
  return { busy, once };
}
