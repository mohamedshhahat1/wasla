"use client";

import { Search } from "lucide-react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { useEffect, useId, useState, type ReactNode } from "react";

import { cn } from "../cn";
import { Icon } from "../icon";
import { useFocusBack } from "../primitives/closing";
import { focusRing } from "../primitives/styles";

/**
 * The top bar's search (ADR-206): the pill that opens it and the panel itself. Presentational -
 * the app decides what is found, says it in words and acts on the choice. The field keeps the
 * focus; the arrow keys move the active result (WAI-ARIA combobox with a listbox popup).
 */

/** The pill in the top bar: the words and the shortcut on a wide screen, a round button below. */
export function SearchTrigger({
  label,
  shortcut,
  onOpen,
}: {
  label: string;
  shortcut: string;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      data-search-trigger=""
      aria-haspopup="dialog"
      onClick={onOpen}
      className={cn(
        "wasla-press inline-flex size-bar cursor-pointer items-center justify-center gap-3 rounded-full border border-border bg-surface text-text-muted shadow-sm hover:bg-surface-sunken",
        "lg:w-search lg:justify-start lg:ps-5 lg:pe-3",
        focusRing,
      )}
    >
      <Icon icon={Search} name="Search" size={18} />
      <span className="min-w-0 flex-1 truncate text-start text-md max-lg:sr-only">{label}</span>
      <kbd
        aria-hidden="true"
        className="hidden min-h-7 items-center rounded-sm border border-border bg-surface-sunken px-3 font-sans text-xs font-semibold lg:inline-flex"
      >
        <bdi>{shortcut}</bdi>
      </kbd>
    </button>
  );
}

export interface CommandItem {
  key: string;
  label: ReactNode;
  detail?: ReactNode;
  /** An icon or an Avatar. */
  mark?: ReactNode;
  onSelect: () => void;
}

export interface CommandGroup {
  key: string;
  label: string;
  items: CommandItem[];
}

export function CommandPanel({
  open,
  onOpenChange,
  title,
  placeholder,
  query,
  onQueryChange,
  groups,
  busyText,
  emptyText,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  placeholder: string;
  query: string;
  onQueryChange: (query: string) => void;
  groups: CommandGroup[];
  /** Said while the server is being asked; null when it is not. */
  busyText: string | null;
  emptyText: ReactNode;
}) {
  const id = useId();
  // The chosen result by its key: others may arrive above it while the panel is open.
  const [active, setActive] = useState<string | null>(null);
  const flat = groups.flatMap((group) => group.items);
  const index = Math.max(
    0,
    flat.findIndex((item) => item.key === active),
  );
  useEffect(() => setActive(null), [query, open]);
  useEffect(() => {
    if (open) document.getElementById(`${id}-${index}`)?.scrollIntoView({ block: "nearest" });
  }, [id, index, open]);
  const choose = (item: CommandItem | undefined) => {
    if (!item) return;
    onOpenChange(false);
    item.onSelect();
  };
  const focusBack = useFocusBack();
  let position = -1;
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="wasla-scrim fixed inset-0 z-(--z-overlay) bg-scrim" />
        <DialogPrimitive.Content
          aria-describedby={undefined}
          data-command=""
          {...focusBack}
          className="wasla-dialog fixed inset-x-3 top-12 z-(--z-modal) mx-auto max-w-bubble overflow-hidden rounded-xl border border-border bg-surface shadow-lg"
        >
          <DialogPrimitive.Title className="sr-only">{title}</DialogPrimitive.Title>
          <div className="flex items-center gap-3 border-b border-border px-5">
            <Icon icon={Search} name="Search" size={18} className="text-text-muted" />
            <input
              type="text"
              role="combobox"
              aria-label={title}
              aria-expanded={flat.length > 0}
              aria-controls={`${id}-list`}
              aria-autocomplete="list"
              aria-activedescendant={flat.length ? `${id}-${index}` : undefined}
              value={query}
              placeholder={placeholder}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => onQueryChange(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                  event.preventDefault();
                  const step = event.key === "ArrowDown" ? 1 : -1;
                  setActive(
                    flat[Math.max(0, Math.min(flat.length - 1, index + step))]?.key ?? null,
                  );
                } else if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  choose(flat[index]);
                }
              }}
              className="h-dock min-w-0 flex-1 border-0 bg-transparent text-lg font-medium text-text outline-none placeholder:text-text-muted focus-visible:outline-none"
              data-command-input=""
            />
          </div>
          <div className="wasla-scroll max-h-inbox-panel overflow-y-auto p-3">
            <div id={`${id}-list`} role="listbox" aria-label={title}>
              {groups
                .filter((group) => group.items.length)
                .map((group) => (
                  <div key={group.key} role="group" aria-label={group.label}>
                    <p
                      aria-hidden="true"
                      className="wasla-label m-0 px-4 pt-3 pb-2 text-text-muted"
                    >
                      {group.label}
                    </p>
                    {group.items.map((item) => {
                      position += 1;
                      const own = position;
                      const on = own === index;
                      return (
                        // The search field keeps the focus and answers the keys (aria-activedescendant).
                        // eslint-disable-next-line jsx-a11y/click-events-have-key-events
                        <div
                          key={item.key}
                          id={`${id}-${own}`}
                          role="option"
                          tabIndex={-1}
                          aria-selected={on}
                          onMouseMove={() => setActive(item.key)}
                          onClick={() => choose(item)}
                          className={cn(
                            "flex min-h-target cursor-pointer items-center gap-3 rounded-md px-4 py-2 text-text",
                            on && "bg-secondary-subtle",
                          )}
                        >
                          {item.mark ? (
                            <span className="inline-flex w-8 shrink-0 justify-center text-text-muted">
                              {item.mark}
                            </span>
                          ) : null}
                          <span className="flex min-w-0 flex-1 flex-col">
                            <span className="truncate text-control font-strong">{item.label}</span>
                            {item.detail ? (
                              <span className="truncate text-xs text-text-muted">
                                {item.detail}
                              </span>
                            ) : null}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                ))}
            </div>
            <p role="status" className="m-0 px-4 text-center text-sm text-text-muted">
              {busyText ? (
                <span className="block py-4">{busyText}</span>
              ) : flat.length === 0 ? (
                <span className="block py-7">{emptyText}</span>
              ) : null}
            </p>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
