/**
 * What a person is typing into a form while its record is read again: a live update, someone else's
 * save, their own save of another section. A field they have not touched follows the record; one they
 * have changed keeps what was typed until it is saved or cancelled.
 */
import { useState } from "react";

const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);

/** `draft` was started from `before`; the record now says `now`. */
export function followRecord<T extends object>(draft: T, before: T, now: T): T {
  const next = { ...now };
  for (const field of Object.keys(now) as Array<keyof T>) {
    if (!same(draft[field], before[field])) next[field] = draft[field];
  }
  return next;
}

export interface Draft<T> {
  /** Null only while the record itself has not been read. */
  values: T;
  change: (fields: Partial<NonNullable<T>>) => void;
  /** Cancel: back to what is stored. */
  discard: () => void;
  /**
   * A save went through. The fields still as they were sent take what the server stored (it trims);
   * what was typed after the press stays. Called before the record itself is replaced.
   */
  saved: (sent: NonNullable<T>, stored: NonNullable<T>) => void;
}

/** `stored` must keep its identity while the record does (useMemo). */
export function useDraft<T extends object | null>(stored: T): Draft<T> {
  const [held, setHeld] = useState({ values: stored, from: stored });
  let now = held;
  if (held.from !== stored) {
    now = {
      from: stored,
      values:
        held.values && held.from && stored ? followRecord(held.values, held.from, stored) : stored,
    };
    setHeld(now);
  }
  return {
    values: now.values,
    change: (fields) =>
      setHeld((current) =>
        current.values ? { ...current, values: { ...current.values, ...fields } } : current,
      ),
    discard: () => setHeld({ values: stored, from: stored }),
    saved: (sent, answer) =>
      setHeld((current) =>
        current.values
          ? { ...current, values: followRecord(current.values, sent, answer) }
          : current,
      ),
  };
}
