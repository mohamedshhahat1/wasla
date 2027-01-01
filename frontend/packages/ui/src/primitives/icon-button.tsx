import type { LucideIcon } from "lucide-react";
import type { ButtonHTMLAttributes } from "react";

import { cn } from "../cn";
import { Icon } from "../icon";
import { focusRing } from "./styles";

export interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  icon: LucideIcon;
  iconName: string;
  /** Required: an icon button has no visible text, so this is its accessible name. */
  label: string;
  /**
   * `default`: no fill, the well on hover; `raised`: the round white button with a hairline the
   * top bar and card titles carry (the theme switch, the ↗ on a card); `inverse`: on the sidebar.
   */
  tone?: "default" | "raised" | "inverse" | "small" | "action";
}

const tones = {
  default:
    "size-target border-transparent text-text hover:bg-secondary-subtle active:bg-secondary-subtle " +
    "disabled:text-text-muted",
  raised:
    "size-bar border-border bg-surface text-text shadow-sm hover:bg-secondary-subtle " +
    "active:bg-secondary-subtle disabled:text-text-muted",
  inverse:
    "size-target border-transparent text-on-brand hover:bg-console-hover active:bg-console-hover",
  /** The one round accent button (Send). */
  action:
    "size-bar border-transparent bg-action text-on-action shadow-action hover:bg-action-hover " +
    "disabled:bg-secondary-subtle disabled:text-text-muted disabled:shadow-none",
  /** 28px, inside a dense row. */
  small: "size-7 border-transparent text-text-muted hover:bg-secondary-subtle hover:text-text",
} as const;

/** A round button: 40px, 46px when raised (the top bar). */
export function IconButton({
  icon,
  iconName,
  label,
  className,
  type,
  tone = "default",
  ...props
}: IconButtonProps) {
  return (
    <button
      type={type ?? "button"}
      aria-label={label}
      title={label}
      className={cn(
        "wasla-press inline-flex shrink-0 cursor-pointer items-center justify-center",
        "rounded-full border",
        tones[tone],
        "disabled:cursor-not-allowed disabled:hover:bg-transparent",
        focusRing,
        className,
      )}
      {...props}
    >
      <Icon icon={icon} name={iconName} size={18} />
    </button>
  );
}
