/**
 * For what is read outside TanStack Query (the profile, the payment being followed): two reads can
 * be on their way together, and the one asked for last decides, whichever answer lands first.
 */
export class NewestAnswer {
  #asked = 0;
  #kept = 0;

  /** Called when a read is sent. What it returns is called when the answer lands: is it still news? */
  ask(): () => boolean {
    const turn = (this.#asked += 1);
    return () => {
      if (turn < this.#kept) return false;
      this.#kept = turn;
      return true;
    };
  }
}
