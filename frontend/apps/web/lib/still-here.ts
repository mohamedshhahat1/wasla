import { useCallback, useEffect, useRef } from "react";

/**
 * Whether the screen that sent a request is still there when its answer lands: one that was left
 * must not lead the person on from wherever they are now. For a request made outside TanStack
 * Query; a mutation has `mutate`'s own callbacks, which a screen that is gone never runs. Asked as
 * soon as the answer lands: reading the lists again may close the form that sent the request.
 */
export function useStillHere(): () => boolean {
  const here = useRef(true);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);
  return useCallback(() => here.current, []);
}
