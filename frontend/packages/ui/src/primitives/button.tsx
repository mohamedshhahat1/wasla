import { Slot } from "radix-ui";
import type { ButtonHTMLAttributes, ReactNode } from "react";

import { cn } from "../cn";
import { focusRing } from "./styles";

/**
 * The Tend button set (ADR-206): 42px pills, 13.5px text in the 650 weight.
 * - primary: the deep blue with its soft glow - the one main action of a view;
 * - action: the bright blue (6.06:1 with white) - the template's green messaging actions;
 * - secondary: the card white with a hairline, the well on hover;
 * - soft: the well, for quiet repeated actions in a list ("Recall", "Open inbox");
 * - ghost: no fill, the well on hover;
 * - danger: the status red, for destructive actions only.
 */
export type ButtonVariant = "primary" | "action" | "secondary" | "soft" | "ghost" | "danger";
export type ButtonSize = "md" | "sm";

const variants: Record<ButtonVariant, string> = {
  primary:
    "border border-transparent bg-primary text-on-primary shadow-primary " +
    "hover:bg-primary-hover active:bg-primary-pressed",
  action:
    "border border-transparent bg-action text-on-action shadow-action " +
    "hover:bg-action-hover active:bg-action-hover",
  secondary:
    "border border-border bg-surface text-text hover:bg-secondary-subtle active:bg-secondary-subtle",
  soft: "border border-transparent bg-secondary-subtle text-text hover:bg-border active:bg-border",
  ghost:
    "border border-transparent bg-transparent text-text hover:bg-secondary-subtle " +
    "active:bg-secondary-subtle",
  danger:
    "border border-transparent bg-danger text-text-inverse hover:opacity-90 active:opacity-100",
};

const sizes: Record<ButtonSize, string> = {
  md: "min-h-control px-5 text-control",
  sm: "min-h-8 px-4 text-xs",
};

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  /** `sm` (32px) only inside dense lists on a wide screen; a phone gets `md`. */
  size?: ButtonSize;
  /** Render the child element (a link, say) with the button's look and behaviour. */
  asChild?: boolean;
  /**
   * The submit in flight: disabled, `aria-busy`, and a turning ring before the label. The label
   * stays, so the button's name does not change while it works.
   */
  busy?: boolean;
}

export const buttonClasses = (
  variant: ButtonVariant = "primary",
  className?: string,
  size: ButtonSize = "md",
) =>
  cn(
    "wasla-press inline-flex min-w-target cursor-pointer select-none items-center justify-center",
    "gap-2 whitespace-nowrap rounded-full font-strong leading-tight no-underline",
    "disabled:cursor-not-allowed disabled:border-transparent disabled:bg-secondary-subtle",
    "disabled:text-text-muted disabled:shadow-none disabled:opacity-100",
    "aria-busy:cursor-progress",
    focusRing,
    sizes[size],
    variants[variant],
    className,
  );

/** The busy ring, drawn in CSS: a circle whose one quarter is transparent, turning. */
export function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      data-spinner=""
      className={cn(
        "wasla-spinner inline-block size-4 shrink-0 rounded-full border-2 border-current border-e-transparent",
        className,
      )}
    />
  );
}

export function Button({
  variant = "primary",
  size = "md",
  asChild = false,
  busy = false,
  className,
  type,
  disabled,
  children,
  ...props
}: ButtonProps) {
  if (asChild) {
    return (
      <Slot.Root className={buttonClasses(variant, className, size)} {...props}>
        {children}
      </Slot.Root>
    );
  }
  const content: ReactNode = busy ? (
    <>
      <Spinner />
      {children}
    </>
  ) : (
    children
  );
  return (
    <button
      type={type ?? "button"}
      className={buttonClasses(variant, className, size)}
      disabled={disabled || busy}
      {...(busy ? { "aria-busy": true } : {})}
      {...props}
    >
      {content}
    </button>
  );
}
