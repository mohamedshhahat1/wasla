"use client";

import { X } from "lucide-react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { useId, useState, type ReactNode } from "react";

import { cn } from "../cn";
import { Button } from "./button";
import { noPressWhileClosing, useFocusBack } from "./closing";
import { IconButton } from "./icon-button";
import { Input } from "./input";

export interface DialogProps {
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** The element that opens the dialog (rendered as the Radix trigger). */
  trigger?: ReactNode;
  title: ReactNode;
  description?: ReactNode;
  /** The close button's accessible name, in the page's language. */
  closeLabel: string;
  children?: ReactNode;
  footer?: ReactNode;
}

/** A modal dialog: focus trapped, Escape closes, focus returns, the close button at the inline end. */
export function Dialog({
  open,
  defaultOpen,
  onOpenChange,
  trigger,
  title,
  description,
  closeLabel,
  children,
  footer,
}: DialogProps) {
  const focusBack = useFocusBack(Boolean(trigger));
  const rootProps = {
    ...(open === undefined ? {} : { open }),
    ...(defaultOpen === undefined ? {} : { defaultOpen }),
    ...(onOpenChange ? { onOpenChange } : {}),
  };
  return (
    <DialogPrimitive.Root {...rootProps}>
      {trigger ? <DialogPrimitive.Trigger asChild>{trigger}</DialogPrimitive.Trigger> : null}
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="wasla-scrim fixed inset-0 z-(--z-overlay) bg-scrim" />
        <DialogPrimitive.Content
          className={cn(
            "fixed inset-x-0 top-1/2 z-(--z-modal) mx-auto w-full max-w-prose -translate-y-1/2",
            "wasla-dialog max-h-full overflow-y-auto rounded-xl border border-border bg-surface-raised p-7 shadow-lg",
          )}
          {...(description ? {} : { "aria-describedby": undefined })}
          {...noPressWhileClosing}
          {...focusBack}
        >
          <div className="flex items-start justify-between gap-4">
            <DialogPrimitive.Title className="m-0 text-xl font-semibold text-text">
              {title}
            </DialogPrimitive.Title>
            <DialogPrimitive.Close asChild>
              <IconButton icon={X} iconName="X" label={closeLabel} data-dialog-close="" />
            </DialogPrimitive.Close>
          </div>
          {description ? (
            <DialogPrimitive.Description className="mt-3 text-md text-text-muted">
              {description}
            </DialogPrimitive.Description>
          ) : null}
          {children ? <div className="mt-5">{children}</div> : null}
          {footer ? <div className="mt-7 flex flex-wrap justify-end gap-3">{footer}</div> : null}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

export interface ConfirmDialogProps extends Omit<DialogProps, "children" | "footer"> {
  /** The text the person must type to enable the action (a slug, an email). */
  confirmationText: string;
  /** The instruction above the field, e.g. "Type acme to confirm". */
  confirmationLabel: ReactNode;
  confirmLabel: string;
  cancelLabel: string;
  onConfirm: () => void;
  /** The confirmed action is running: the button says so and takes no second press. */
  busy?: boolean;
  /** Why the action was refused: read out, above the field. */
  problem?: ReactNode;
}

/** A dialog for irreversible actions: the action stays disabled until the target is typed. */
export function ConfirmDialog({
  confirmationText,
  confirmationLabel,
  confirmLabel,
  cancelLabel,
  onConfirm,
  busy = false,
  problem,
  onOpenChange,
  ...dialog
}: ConfirmDialogProps) {
  const fieldId = useId();
  const [typed, setTyped] = useState("");
  const matches = typed === confirmationText;
  const close = (next: boolean) => {
    if (!next) setTyped("");
    onOpenChange?.(next);
  };
  return (
    <Dialog
      {...dialog}
      onOpenChange={close}
      footer={
        <>
          <DialogPrimitive.Close asChild>
            <Button variant="secondary">{cancelLabel}</Button>
          </DialogPrimitive.Close>
          {/* Busy without `disabled`: Firefox takes the focus from a button that is disabled under
              it, and the keyboard with it (KY-02). */}
          <Button
            variant="danger"
            disabled={!matches}
            aria-disabled={busy || undefined}
            aria-busy={busy || undefined}
            onClick={() => matches && !busy && onConfirm()}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      {problem ? <div className="mb-4">{problem}</div> : null}
      <label htmlFor={fieldId} className="mb-2 block text-sm text-text">
        {confirmationLabel}
      </label>
      <Input
        id={fieldId}
        value={typed}
        autoComplete="off"
        spellCheck={false}
        onChange={(event) => setTyped(event.target.value)}
      />
    </Dialog>
  );
}
