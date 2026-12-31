import { MessagesSquare, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "../cn";
import { Icon } from "../icon";

/**
 * Layout composites (ADR-206, the Tend look): the frames screens are built from, so apps/* never
 * carry a raw value. None of them holds product logic or calls the API; every word comes in as a
 * prop.
 */

/**
 * The product's mark: a rounded light-blue tile with a speech-bubble glyph, the name in the bold
 * weight and, under it, an optional quieter line (the workspace). There is no logo file yet.
 */
export function Wordmark({
  name,
  detail,
  tone = "default",
  className,
}: {
  /** "Wasla" in Latin locales, "وصلة" in Arabic - the app-name translation. */
  name: string;
  /** A quieter line under the name: the workspace in the sidebar. */
  detail?: ReactNode;
  /** `inverse` on the dark sidebar and the brand panel. */
  tone?: "default" | "inverse";
  className?: string;
}) {
  return (
    <span data-wordmark="" className={cn("inline-flex min-w-0 items-center gap-3", className)}>
      <span
        aria-hidden="true"
        className="inline-flex size-9 shrink-0 items-center justify-center rounded-md bg-side-pill text-on-side-pill shadow-sm"
      >
        <Icon icon={MessagesSquare} name="MessagesSquare" size={22} />
      </span>
      <span className="flex min-w-0 flex-col in-data-side-nav:max-lg:sr-only">
        <span
          className={cn(
            "text-2xl leading-tight font-bold tracking-tight",
            tone === "inverse" ? "text-on-brand" : "text-text",
          )}
        >
          {name}
        </span>
        {detail ? (
          <span
            className={cn(
              "min-w-0 truncate text-xs font-medium",
              tone === "inverse" ? "text-on-brand-muted" : "text-text-muted",
            )}
          >
            {detail}
          </span>
        ) : null}
      </span>
    </span>
  );
}

/**
 * The dark brand panel beside the auth forms: the wordmark, one line of promise and a quiet dot
 * pattern drawn in CSS (no image file, no other origin).
 */
export function BrandPanel({
  name,
  promise,
  detail,
  className,
}: {
  /** The wordmark at the top; left out where the page header already carries it. */
  name?: string;
  /** One short line (RS-04). */
  promise: ReactNode;
  /** An optional second, quieter line. */
  detail?: ReactNode;
  className?: string;
}) {
  return (
    <div
      data-brand-panel=""
      data-brand-surface=""
      className={cn(
        "wasla-brand-pattern relative flex flex-col justify-between gap-8 overflow-hidden bg-brand",
        "px-7 py-10 text-on-brand lg:p-10",
        className,
      )}
    >
      {name ? <Wordmark name={name} tone="inverse" /> : <span aria-hidden="true" />}
      <div className="flex flex-col gap-3">
        <p className="m-0 max-w-form text-3xl leading-tight font-bold tracking-tight text-balance text-on-brand lg:text-4xl">
          {promise}
        </p>
        {detail ? <p className="m-0 text-lg text-on-brand-muted">{detail}</p> : null}
      </div>
    </div>
  );
}

/**
 * The auth screens' frame: on a wide screen one 22px card split in two - the form on the card
 * white and the brand panel at the inline end (inline-start in RTL, by logical order); on a phone
 * the brand panel becomes a short band above the form.
 */
export function AuthLayout({
  brand,
  children,
  className,
}: {
  /** A BrandPanel. */
  brand: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div
      data-auth-layout=""
      className={cn(
        "mx-auto grid w-full max-w-auth overflow-hidden rounded-xl border border-border bg-surface",
        "wasla-auth-grid shadow-md lg:min-h-hero",
        className,
      )}
    >
      <div className="order-2 flex justify-center px-5 py-8 sm:px-10 lg:order-1 lg:py-12">
        <div className="w-full max-w-form">{children}</div>
      </div>
      <div className="wasla-auth-brand order-1 flex lg:order-2">{brand}</div>
    </div>
  );
}

/** The one card: the card white, a hairline, 22px corners and the long soft shadow. */
export function Card({
  children,
  className,
  as: Tag = "section",
  ...rest
}: {
  children: ReactNode;
  className?: string;
  as?: "section" | "div" | "article";
} & Record<`data-${string}` | `aria-${string}`, string | undefined>) {
  return (
    <Tag
      data-card=""
      className={cn("rounded-xl border border-border bg-surface p-5 shadow-sm sm:p-6", className)}
      {...rest}
    >
      {children}
    </Tag>
  );
}

/**
 * A card's title row: a small icon, the title (an h2 by default) in the bold weight, and at the
 * inline end a quiet line or an action (the round ↗ button).
 */
export function CardHeader({
  title,
  icon,
  iconName,
  end,
  headingLevel = 2,
  className,
}: {
  title: ReactNode;
  icon?: LucideIcon;
  iconName?: string;
  end?: ReactNode;
  headingLevel?: 2 | 3;
  className?: string;
}) {
  const Heading = headingLevel === 2 ? "h2" : "h3";
  return (
    <div
      data-card-header=""
      className={cn("mb-5 flex min-h-target flex-wrap items-center gap-x-3 gap-y-2", className)}
    >
      <Heading className="m-0 flex min-w-0 items-center gap-3 text-lg leading-tight font-bold text-text">
        {icon ? (
          <span aria-hidden="true" className="inline-flex text-primary">
            <Icon icon={icon} name={iconName ?? "Icon"} size={18} />
          </span>
        ) : null}
        {title}
      </Heading>
      {end ? (
        <div className="ms-auto flex items-center gap-2 text-sm text-text-muted">{end}</div>
      ) : null}
    </div>
  );
}

/**
 * A page's heading: an optional small line above it (the date, the workspace), the 36px h1 in the
 * bold weight, an optional line under it and the actions at the inline end.
 */
export function PageHeader({
  title,
  eyebrow,
  description,
  actions,
  className,
}: {
  title: ReactNode;
  eyebrow?: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <header
      className={cn("flex flex-wrap items-end justify-between gap-x-6 gap-y-4 pb-2", className)}
      data-page-header=""
    >
      <div className="flex min-w-0 flex-col gap-1">
        {eyebrow ? <p className="m-0 text-control font-medium text-text-muted">{eyebrow}</p> : null}
        <h1 className="m-0 text-4xl leading-tight font-bold tracking-tight text-text">{title}</h1>
        {description ? <p className="m-0 text-md text-text-muted">{description}</p> : null}
      </div>
      {actions ? (
        <div className="flex flex-wrap items-center gap-3 max-md:w-full max-md:*:flex-1">
          {actions}
        </div>
      ) : null}
    </header>
  );
}

/** The uppercase section label ("TAGS", "WORKSPACE"): small, wide-set, muted. */
export function SectionLabel({ children, className }: { children: ReactNode; className?: string }) {
  return <p className={cn("wasla-label m-0 text-text-muted", className)}>{children}</p>;
}
