import { Search, X } from "lucide-react";
import type { InputHTMLAttributes, TextareaHTMLAttributes } from "react";

import { cn } from "../cn";
import { Icon } from "../icon";
import { controlBase } from "./styles";

export type InputProps = InputHTMLAttributes<HTMLInputElement>;

export function Input({ className, ...props }: InputProps) {
  return <input className={cn(controlBase, className)} {...props} />;
}

export type TextareaProps = TextareaHTMLAttributes<HTMLTextAreaElement>;

export function Textarea({ className, rows, ...props }: TextareaProps) {
  return <textarea rows={rows ?? 4} className={cn(controlBase, "py-3", className)} {...props} />;
}

/** A search field as a quiet pill: the glass, the field and, once typed in, its clear button. */
export function SearchField({
  id,
  label,
  placeholder,
  value,
  onChange,
  clearLabel,
  describedBy,
  className,
  ...rest
}: {
  id: string;
  /** The field's name; the placeholder is only a hint. */
  label: string;
  placeholder?: string;
  value: string;
  onChange: (value: string) => void;
  clearLabel: string;
  describedBy?: string | undefined;
  className?: string;
} & Record<`data-${string}`, string | undefined>) {
  return (
    <div
      className={cn(
        "flex min-h-target min-w-0 flex-1 items-center gap-3 rounded-full border border-border bg-surface-sunken ps-4 pe-2",
        "focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-focus",
        className,
      )}
    >
      <Icon icon={Search} name="Search" size={18} className="text-text-muted" />
      <input
        id={id}
        type="search"
        aria-label={label}
        aria-describedby={describedBy}
        placeholder={placeholder ?? label}
        value={value}
        autoComplete="off"
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
        className="min-w-0 flex-1 self-stretch border-0 bg-transparent text-md text-text outline-none placeholder:text-text-muted focus-visible:outline-none"
        {...rest}
      />
      {value ? (
        <button
          type="button"
          aria-label={clearLabel}
          onClick={() => onChange("")}
          className="inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-full text-text-muted hover:text-text focus-visible:outline-2 focus-visible:outline-focus"
        >
          <Icon icon={X} name="X" size={14} />
        </button>
      ) : null}
    </div>
  );
}
