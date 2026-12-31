/** Shared class lists: the primitives' look, entirely in role tokens (ADR-206, the Tend look). */

/** The ring: 2px in the focus blue on a 2px offset, at once, never animated (CM-06). */
export const focusRing =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus";

/**
 * Text fields: 42px tall, 12px corners, the raised white on the card, a 3:1 boundary
 * (border-strong) so the field is found without its label, the primary on hover, the status red
 * when invalid (the message is FormField's). 14px text; 16px on a phone (styles.css, no iOS zoom).
 */
export const controlBase =
  "min-h-field w-full rounded-md border border-border-strong bg-surface-raised px-4 text-md " +
  "text-text placeholder:text-text-muted " +
  "hover:border-primary disabled:cursor-not-allowed disabled:border-border " +
  "disabled:bg-surface-sunken disabled:text-text-muted aria-invalid:border-danger " +
  focusRing;

/** Popover, menu and select panels: raised white, a hairline, the long shadow, 16px corners. */
export const popupSurface =
  "wasla-pop z-(--z-dropdown) min-w-(--radix-popper-anchor-width) rounded-lg border border-border " +
  "bg-surface-raised p-2 text-md text-text shadow-lg";

/** Menu and list items: the well on highlight, the primary for the checked one. */
export const itemBase =
  "flex min-h-target cursor-pointer select-none items-center gap-3 rounded-sm px-3 text-md " +
  "font-medium outline-none data-highlighted:bg-secondary-subtle " +
  "data-disabled:cursor-not-allowed data-disabled:text-text-muted " +
  "data-[state=checked]:font-semibold data-[state=checked]:text-primary";

/** The small pill a count or a status sits in (11.5px, bold). */
export const pillBase =
  "inline-flex items-center gap-2 whitespace-nowrap rounded-full px-3 py-2 text-2xs " +
  "font-bold leading-none";
