"use client";

import {
  Check,
  ChevronDown,
  Circle,
  CircleAlert,
  CircleHelp,
  Info,
  TriangleAlert,
  X,
  type LucideIcon,
} from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { cn } from "../cn";
import { Icon } from "../icon";
import { IconButton } from "../primitives/icon-button";
import { focusRing, pillBase } from "../primitives/styles";

/**
 * Status, data and checklist composites (FE-3, UI3-02). A status always has words and an icon,
 * never colour alone (WCAG 1.4.1); red, amber and green only for a status; information is blue.
 */

export type StatusTone = "danger" | "warning" | "info" | "success" | "neutral";

const toneIcon: Record<StatusTone, { icon: LucideIcon; name: string }> = {
  danger: { icon: CircleAlert, name: "CircleAlert" },
  warning: { icon: TriangleAlert, name: "TriangleAlert" },
  info: { icon: Info, name: "Info" },
  success: { icon: Check, name: "Check" },
  neutral: { icon: Circle, name: "Circle" },
};

const bannerTone: Record<Exclude<StatusTone, "neutral" | "success">, string> = {
  danger: "bg-danger-subtle",
  warning: "bg-warning-subtle",
  info: "bg-info-subtle",
};

const iconTone: Record<StatusTone, string> = {
  danger: "text-danger",
  warning: "text-warning",
  info: "text-info",
  success: "text-success",
  neutral: "text-text-muted",
};

export interface BannerProps {
  tone: "danger" | "warning" | "info";
  title: ReactNode;
  children?: ReactNode;
  /** One action (a Button or a link). */
  action?: ReactNode;
  /** A banner that may be put away for the session has this, with its button's name. */
  onDismiss?: () => void;
  dismissLabel?: string;
  /** Kept on the element for tests and the gate's own ordering. */
  name?: string;
}

/**
 * One line of state across the page, under the top bar: compact, so a status colour never
 * becomes the screen (VQ3-02: status ≤ 8 % on a gate screen).
 */
export function Banner({
  tone,
  title,
  children,
  action,
  onDismiss,
  dismissLabel,
  name,
}: BannerProps) {
  const icon = toneIcon[tone];
  return (
    <div
      data-banner={name ?? ""}
      data-tone={tone}
      className={cn(
        "flex flex-wrap items-start gap-x-3 gap-y-2 border-b border-border px-4 py-3 sm:px-6 lg:px-8",
        bannerTone[tone],
      )}
    >
      <Icon icon={icon.icon} name={icon.name} className={cn("mt-1", iconTone[tone])} />
      {/* A basis, so on a phone the action wraps under the words instead of squeezing them (FE-6). */}
      <div className="flex min-w-0 flex-1 basis-60 flex-col gap-1">
        <p className="m-0 text-md font-semibold text-text">{title}</p>
        {children ? <div className="m-0 text-sm text-text">{children}</div> : null}
      </div>
      {action ? <div className="flex items-center">{action}</div> : null}
      {onDismiss && dismissLabel ? (
        <IconButton icon={X} iconName="X" label={dismissLabel} onClick={onDismiss} />
      ) : null}
    </div>
  );
}

/**
 * The banner area (GT-09): a named region; at most two banners visible, the rest behind one
 * disclosure button that says how many there are.
 */
export function BannerStack({
  label,
  banners,
  moreLabel,
  fewerLabel,
}: {
  label: string;
  /** Already in precedence order. */
  banners: Array<{ key: string; node: ReactNode }>;
  moreLabel: (hidden: number) => string;
  fewerLabel: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const panelId = useId();
  if (banners.length === 0) return null;
  const shown = expanded ? banners : banners.slice(0, 2);
  const hidden = banners.length - 2;
  return (
    <section aria-label={label} data-banner-stack="">
      <div id={panelId}>
        {shown.map((banner) => (
          <div key={banner.key}>{banner.node}</div>
        ))}
      </div>
      {hidden > 0 ? (
        <div className="flex border-b border-border bg-surface px-4 sm:px-6 lg:px-8">
          <button
            type="button"
            aria-expanded={expanded}
            aria-controls={panelId}
            onClick={() => setExpanded((open) => !open)}
            className={cn(
              "inline-flex min-h-target cursor-pointer items-center gap-2 border-0 bg-transparent px-0",
              "text-sm font-medium text-primary underline underline-offset-4",
              focusRing,
            )}
          >
            <Icon
              icon={ChevronDown}
              name="ChevronDown"
              size={16}
              className={expanded ? "rotate-180" : undefined}
            />
            {expanded ? fewerLabel : moreLabel(hidden)}
          </button>
        </div>
      ) : null}
    </section>
  );
}

const badgeTone: Record<StatusTone, string> = {
  danger: "bg-danger-subtle text-danger",
  warning: "bg-warning-subtle text-warning",
  info: "bg-info-subtle text-info",
  success: "bg-success-subtle text-success",
  // An inset hairline keeps the pill's edge on a fill like its own (FEF-39); inset, so no badge
  // grows or moves.
  neutral: "bg-secondary-subtle text-text ring-1 ring-inset ring-border",
};

/** A small status pill (11.5px, bold): text and an icon, never colour alone. */
export function Badge({
  tone = "neutral",
  icon = true,
  children,
}: {
  tone?: StatusTone;
  icon?: boolean;
  children: ReactNode;
}) {
  const mark = toneIcon[tone];
  return (
    <span data-badge={tone} className={cn(pillBase, badgeTone[tone])}>
      {icon ? <Icon icon={mark.icon} name={mark.name} size={12} strokeWidth={2.5} /> : null}
      {children}
    </span>
  );
}

/**
 * The Tend stat card: an icon in a small well and the label on top, the number in 30px heavy
 * figures, and an optional pill or line beside it.
 */
export function StatCard({
  label,
  value,
  sub,
  icon,
  iconName,
  testId,
}: {
  label: ReactNode;
  value: ReactNode;
  sub?: ReactNode;
  icon?: LucideIcon;
  iconName?: string;
  testId?: string;
}) {
  return (
    <div
      data-stat-card=""
      data-testid={testId}
      className="flex flex-col gap-3 rounded-xl border border-border bg-surface px-4 py-4 shadow-sm md:px-5 md:pt-5"
    >
      <p className="m-0 flex items-center gap-3 text-control font-strong text-text-muted">
        {icon ? (
          <span
            aria-hidden="true"
            className="hidden size-8 shrink-0 items-center justify-center rounded-sm bg-info-subtle text-primary md:inline-flex"
          >
            <Icon icon={icon} name={iconName ?? "Icon"} size={16} />
          </span>
        ) : null}
        {label}
      </p>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <p className="wasla-tabular m-0 text-3xl leading-tight font-bold tracking-stat text-text">
          <bdi>{value}</bdi>
        </p>
        {sub ? (
          <span className={cn(pillBase, "bg-secondary-subtle text-text-muted")}>{sub}</span>
        ) : null}
      </div>
    </div>
  );
}

/**
 * Used out of a total, as text and a bar. role="meter" (WAI-ARIA 1.2,
 * https://www.w3.org/TR/wai-aria-1.2/#meter): a scalar within a known range, not a task's progress.
 * "Over" is said in words beside the bar, never by its colour alone.
 */
export function Meter({
  label,
  value,
  max,
  valueText,
  over = false,
  overLabel,
}: {
  label: string;
  value: number;
  max: number;
  /** The words a screen reader hears and the line under the bar shows ("2 of 3 in use"). */
  valueText: string;
  over?: boolean;
  overLabel?: string;
}) {
  const id = useId();
  const safeMax = max > 0 ? max : 1;
  const ratio = Math.max(0, Math.min(1, value / safeMax));
  return (
    <div className="flex flex-col gap-2" data-meter="">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span id={id} className="text-sm font-medium text-text">
          {label}
        </span>
        <span className="text-sm text-text-muted">
          <bdi>{valueText}</bdi>
        </span>
      </div>
      <div
        role="meter"
        aria-labelledby={id}
        aria-valuemin={0}
        aria-valuemax={safeMax}
        aria-valuenow={Math.min(value, safeMax)}
        aria-valuetext={valueText}
        className="h-2 w-full overflow-hidden rounded-full bg-secondary-subtle"
      >
        <div
          className={cn("h-full rounded-full", over ? "bg-warning" : "bg-primary")}
          style={{ inlineSize: `${Math.round(ratio * 100)}%` }}
        />
      </div>
      {over && overLabel ? <Badge tone="warning">{overLabel}</Badge> : null}
    </div>
  );
}

export type ChecklistState = "done" | "undone" | "unknown";

export interface ChecklistItem {
  key: string;
  label: ReactNode;
  state: ChecklistState;
  /** A short line under the label (what to do, or that it comes later). */
  detail?: ReactNode;
  action?: ReactNode;
}

const stepIcon: Record<ChecklistState, { icon: LucideIcon; name: string; tone: string }> = {
  done: { icon: Check, name: "Check", tone: "bg-success-subtle text-success" },
  undone: {
    icon: Circle,
    name: "Circle",
    tone: "bg-surface text-text-muted border border-border-strong",
  },
  unknown: { icon: CircleHelp, name: "CircleHelp", tone: "bg-warning-subtle text-warning" },
};

/** Steps with a state each, said in words beside the icon. */
export function Checklist({
  items,
  stateLabels,
  columns = false,
}: {
  items: ChecklistItem[];
  /** Side by side on a wide screen (home). */
  columns?: boolean;
  stateLabels: Record<ChecklistState, string>;
}) {
  return (
    <ol
      className={cn(
        "m-0 list-none gap-3 p-0",
        columns ? "grid md:grid-cols-2 xl:grid-cols-5" : "flex flex-col",
      )}
      data-checklist=""
    >
      {items.map((item) => {
        const mark = stepIcon[item.state];
        return (
          <li
            key={item.key}
            data-step={item.key}
            data-state={item.state}
            className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface-sunken px-4 py-3"
          >
            <span
              className={cn(
                "inline-flex size-8 shrink-0 items-center justify-center rounded-full",
                mark.tone,
              )}
            >
              <Icon icon={mark.icon} name={mark.name} size={16} />
            </span>
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <p className="m-0 text-md font-medium text-text">
                {item.label}
                <span className="sr-only"> - {stateLabels[item.state]}</span>
              </p>
              {item.detail ? <p className="m-0 text-sm text-text-muted">{item.detail}</p> : null}
            </div>
            <span aria-hidden="true" className="text-sm text-text-muted">
              {stateLabels[item.state]}
            </span>
            {item.action ? (
              // A label longer than the step's column takes a second line, never the next column.
              <div className="flex w-full max-w-full *:max-w-full *:text-center *:whitespace-normal sm:w-auto">
                {item.action}
              </div>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}

/** Label / value rows (a connection's facts). */
export function KeyValueList({
  items,
  narrow = false,
}: {
  items: Array<{ key: string; label: ReactNode; value: ReactNode }>;
  /** In a side panel: a line each, the label at the start and the value at the end. */
  narrow?: boolean;
}) {
  return (
    <dl
      className={cn("m-0 grid grid-cols-1 gap-x-6", narrow ? "gap-y-3" : "gap-y-4 sm:grid-cols-2")}
      data-key-values=""
    >
      {items.map((item) => (
        <div
          key={item.key}
          className={cn(
            "flex min-w-0",
            narrow ? "flex-wrap items-center justify-between gap-x-4" : "flex-col gap-1",
          )}
          data-key={item.key}
        >
          <dt className="text-sm text-text-muted">{item.label}</dt>
          <dd className="m-0 break-words text-md text-text">{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export type LiveState = "live" | "connecting" | "paused" | "down" | "off";

/**
 * The live-updates mark (GT-08), drawn as the Tend clock pill: a white pill with a hairline, a
 * still dot - green when live, since green means OK - and the word. Nothing loops (CM-06).
 * `card` is the same state as the sidebar's bottom card. The announcement is the app's.
 */
export function LiveIndicator({
  state,
  label,
  variant = "pill",
  detail,
  time,
}: {
  state: LiveState;
  label: string;
  variant?: "pill" | "card";
  /** The card's quieter second line. */
  detail?: ReactNode;
  /** The clock shown before the state ("10:40 AM"), in the page's digits. */
  time?: string | null;
}) {
  const dot = (
    <span
      aria-hidden="true"
      className={cn(
        "inline-block size-2 shrink-0 rounded-full",
        state === "live"
          ? "wasla-halo bg-success text-success"
          : "border-2 border-text-muted bg-transparent",
      )}
    />
  );
  if (variant === "card") {
    return (
      <div
        data-live-indicator={state}
        className="flex items-start gap-3 rounded-lg bg-console-hover px-3 py-3 text-on-brand"
      >
        <span
          aria-hidden="true"
          className={cn(
            "mt-1 inline-block size-2 shrink-0 rounded-full",
            state === "live" ? "bg-success-on-brand" : "border-2 border-on-brand-muted",
          )}
        />
        <div className="flex min-w-0 flex-col gap-1">
          <p className="m-0 text-sm leading-tight font-bold text-on-brand">{label}</p>
          {detail ? <p className="m-0 text-xs text-on-brand-muted">{detail}</p> : null}
        </div>
      </div>
    );
  }
  return (
    <span
      data-live-indicator={state}
      className="inline-flex min-h-bar items-center gap-3 rounded-full border border-border bg-surface px-4 text-text shadow-sm"
    >
      {dot}
      {time ? (
        <bdi className="wasla-tabular text-lg leading-none font-bold tracking-tight">{time}</bdi>
      ) : null}
      <span className="max-w-menu truncate text-xs font-medium text-text-muted">{label}</span>
    </span>
  );
}

const stateBand: Record<"danger" | "warning" | "info", string> = {
  danger: "bg-danger-subtle text-danger",
  warning: "bg-warning-subtle text-warning",
  info: "bg-info-subtle text-info",
};

/** A full state in place of a page (suspended, access withdrawn): an icon band, a heading, words. */
export function StatusState({
  tone,
  title,
  description,
  action,
  headingId,
  className,
}: {
  tone: "danger" | "warning" | "info";
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  /** So the app can move focus to the heading when the state appears (GT-09). */
  headingId?: string;
  className?: string;
}) {
  const mark = toneIcon[tone];
  const band = stateBand[tone];
  return (
    <section
      data-status-state={tone}
      className={cn(
        "mx-auto flex w-full max-w-prose flex-col overflow-hidden rounded-xl border border-border bg-surface text-center shadow-sm",
        className,
      )}
    >
      <div aria-hidden="true" className="flex justify-center bg-secondary-subtle py-10">
        <span className={cn("inline-flex size-14 items-center justify-center rounded-full", band)}>
          <Icon icon={mark.icon} name={mark.name} size={28} />
        </span>
      </div>
      <div className="flex flex-col items-center gap-4 px-6 py-8 sm:px-10">
        <h1
          id={headingId}
          tabIndex={-1}
          className="m-0 text-2xl font-bold leading-tight tracking-tight text-text outline-none"
        >
          {title}
        </h1>
        {description ? <div className="m-0 text-md text-text-muted">{description}</div> : null}
        {action ? <div className="mt-3 flex flex-wrap justify-center gap-3">{action}</div> : null}
      </div>
    </section>
  );
}
