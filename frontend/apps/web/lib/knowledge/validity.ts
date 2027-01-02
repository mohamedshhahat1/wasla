/**
 * The days a document answers on, as instants: from the start of the first day to the end of the
 * last, where the person choosing them is. A bare date is read as UTC midnight, which ended a
 * document at the start of the last day it was meant to be good for.
 */
export const dayStart = (day: string) => new Date(`${day}T00:00:00`).toISOString();
export const dayEnd = (day: string) => new Date(`${day}T23:59:59.999`).toISOString();
