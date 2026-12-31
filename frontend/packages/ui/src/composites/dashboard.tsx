import { ArrowUpRight, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "../cn";
import { Icon } from "../icon";
import { focusRing } from "../primitives/styles";
import { Avatar } from "./inbox";

/**
 * The dashboard's pieces (ADR-206, the Tend "Today" page): the round link at a card's end, the
 * board with its columns, a named bar, the small rows of a card and the two-line chart.
 * Presentational: figures and words come from the app.
 */

/** The look of the round ↗ link at the end of a card's title; the app renders its own link. */
export const roundLinkClasses = cn(
  "wasla-press inline-flex size-target shrink-0 items-center justify-center rounded-full border border-border bg-surface text-text no-underline hover:bg-surface-sunken",
  focusRing,
);

export function RoundLinkIcon() {
  return <Icon icon={ArrowUpRight} name="ArrowUpRight" size={16} className="wasla-flip-rtl" />;
}

export type BoardTone = "muted" | "apricot" | "blue" | "lilac";

const dotTone: Record<BoardTone, string> = {
  muted: "bg-text-faint text-text-faint",
  apricot: "bg-data-apricot text-data-apricot",
  blue: "bg-chart-1 text-chart-1",
  lilac: "bg-data-lilac text-data-lilac",
};

const edgeTone: Record<BoardTone, string> = {
  muted: "border-s-border",
  apricot: "border-s-data-apricot",
  blue: "border-s-chart-1",
  lilac: "border-s-data-lilac",
};

/**
 * Columns side by side; narrower than its content it scrolls sideways, as on a phone - so it is a
 * named stop of the keyboard, which scrolls it with the arrows even when no card is in it.
 */
export function Board({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div
      role="group"
      aria-label={label}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region
      tabIndex={0}
      className={cn("wasla-strip rounded-lg", focusRing)}
      data-board=""
    >
      <div className="grid min-w-board grid-cols-4 gap-4">{children}</div>
    </div>
  );
}

export function BoardColumn({
  title,
  count,
  tone,
  footer,
  children,
}: {
  title: string;
  count: ReactNode;
  tone: BoardTone;
  footer?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <section
      aria-label={title}
      className="flex min-w-0 flex-col rounded-lg border border-border bg-surface-sunken p-3"
    >
      <div className="flex items-center gap-3 px-2 pt-1 pb-4">
        <span aria-hidden="true" className={cn("size-3 rounded-full", dotTone[tone])} />
        <h3 className="m-0 min-w-0 truncate text-control font-bold text-text">{title}</h3>
        <span className="wasla-tabular ms-auto rounded-full border border-border bg-surface px-3 text-xs font-bold text-text">
          {count}
        </span>
      </div>
      <ul className="m-0 flex list-none flex-col gap-3 p-0">{children}</ul>
      {footer ? (
        <div className="py-4 text-center text-sm font-semibold text-text-muted">{footer}</div>
      ) : null}
    </section>
  );
}

export function BoardCard({
  name,
  title,
  detail,
  tone,
  start,
  action,
}: {
  /** The plain name, for the initials. */
  name: string;
  /** The name as a link. */
  title: ReactNode;
  detail?: ReactNode;
  tone: BoardTone;
  start?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <li
      className={cn(
        "rounded-nav border border-border bg-surface p-3",
        tone !== "muted" && "border-s-2",
        edgeTone[tone],
      )}
    >
      <div className="flex items-center gap-3">
        <Avatar name={name} size="sm" />
        <div className="flex min-w-0 flex-col">
          <span className="truncate text-control font-strong text-text">{title}</span>
          {detail ? <span className="truncate text-xs text-text-muted">{detail}</span> : null}
        </div>
      </div>
      {start || action ? (
        <div className="mt-3 flex items-center justify-between gap-2">
          <span className="min-w-0 truncate text-xs font-strong text-text-muted">{start}</span>
          {action}
        </div>
      ) : null}
    </li>
  );
}

/** One line of a small bar list: its name, the bar, the figure. */
export function BarLine({
  label,
  value,
  valueText,
  max,
  tone = "blue",
}: {
  label: string;
  value: number;
  valueText: string;
  max: number;
  tone?: BoardTone | "cyan";
}) {
  const share = Math.max(0, Math.min(1, value / (max > 0 ? max : 1)));
  return (
    <div className="flex items-center gap-4 text-control" data-bar-line="">
      <dt className="w-1/3 shrink-0 text-text-muted">{label}</dt>
      <dd className="m-0 flex min-w-0 flex-1 items-center gap-4">
        <span
          aria-hidden="true"
          className="h-3 min-w-0 flex-1 overflow-hidden rounded-full bg-secondary-subtle"
        >
          <span
            className={cn(
              "block h-full rounded-full",
              tone === "cyan" ? "bg-data-cyan" : dotTone[tone],
            )}
            style={{ inlineSize: `${Math.round(share * 100)}%` }}
          />
        </span>
        <span className="wasla-tabular font-bold text-text">
          <bdi>{valueText}</bdi>
        </span>
      </dd>
    </div>
  );
}

/** Rows separated by hairlines inside a card: a mark, two lines and an action. */
export function CardRows({ label, children }: { label?: string; children: ReactNode }) {
  return (
    <ul aria-label={label} className="m-0 list-none divide-y divide-border p-0">
      {children}
    </ul>
  );
}

export function CardRow({
  mark,
  title,
  detail,
  end,
}: {
  mark?: ReactNode;
  title: ReactNode;
  detail?: ReactNode;
  end?: ReactNode;
}) {
  return (
    <li className="flex items-center gap-4 py-3">
      {mark}
      <div className="flex min-w-0 flex-1 flex-col">
        <span className="text-control font-strong text-text">{title}</span>
        {detail ? <span className="truncate text-xs text-text-muted">{detail}</span> : null}
      </div>
      {end}
    </li>
  );
}

/** A small icon in a round well: the mark of a row that is about an event, not a person. */
export function RowIcon({ icon, iconName }: { icon: LucideIcon; iconName: string }) {
  return (
    <span
      aria-hidden="true"
      className="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-surface-sunken text-primary"
    >
      <Icon icon={icon} name={iconName} size={14} />
    </span>
  );
}

export interface LinePoint {
  label: string;
  first: number;
  second: number;
}

/**
 * Two series over days: the first with a soft fill, the second a plain line, a legend in words
 * and the same figures as a table for screen readers. Time runs left to right in every language.
 */
export function LineSeries({
  caption,
  points,
  firstLabel,
  secondLabel,
  dayLabel,
  ticks,
  formatValue,
}: {
  caption: string;
  points: LinePoint[];
  firstLabel: string;
  secondLabel: string;
  dayLabel: string;
  /** The indexes whose day is written under the chart. */
  ticks: number[];
  formatValue: (value: number) => string;
}) {
  const width = 640;
  const height = 190;
  const start = 40;
  const bottom = height - 24;
  const peak = Math.max(4, ...points.flatMap((point) => [point.first, point.second]));
  const step = 10 ** Math.floor(Math.log10(peak));
  const top = Math.ceil(peak / step / 2) * step * 2;
  const x = (index: number) =>
    start + (index / Math.max(1, points.length - 1)) * (width - start - 12);
  const y = (value: number) => 8 + (1 - value / top) * (bottom - 8);
  const line = (pick: (point: LinePoint) => number) =>
    points
      .map(
        (point, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${y(pick(point)).toFixed(1)}`,
      )
      .join(" ");
  const first = line((point) => point.first);
  return (
    <figure className="m-0 flex flex-col gap-3" data-line-series="">
      <figcaption className="flex flex-wrap gap-5 text-control text-text-muted">
        <span className="sr-only">{caption}</span>
        <span className="inline-flex items-center gap-2">
          <span aria-hidden="true" className="size-3 rounded-full bg-chart-1" />
          {firstLabel}
        </span>
        <span className="inline-flex items-center gap-2">
          <span aria-hidden="true" className="size-3 rounded-full bg-data-coral" />
          {secondLabel}
        </span>
      </figcaption>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="wasla-ltr h-auto w-full"
        aria-hidden="true"
      >
        {[0, top / 2, top].map((value) => (
          <g key={value}>
            <line
              x1={start}
              x2={width - 12}
              y1={y(value)}
              y2={y(value)}
              className="stroke-border"
              strokeDasharray="3 4"
            />
            <text
              x={start - 10}
              y={y(value) + 4}
              textAnchor="end"
              className="fill-text-muted text-2xs"
            >
              {formatValue(value)}
            </text>
          </g>
        ))}
        <path
          d={`${first} L${x(points.length - 1)},${y(0)} L${x(0)},${y(0)} Z`}
          className="fill-chart-1 opacity-10"
        />
        <path
          d={first}
          className="fill-none stroke-chart-1"
          strokeWidth={2.2}
          strokeLinejoin="round"
        />
        <path
          d={line((point) => point.second)}
          className="fill-none stroke-data-coral"
          strokeWidth={2.2}
          strokeLinejoin="round"
        />
        {points.map((point, index) => (
          <rect
            key={point.label}
            x={x(index) - (width - start) / points.length / 2}
            y={0}
            width={(width - start) / points.length}
            height={bottom}
            className="fill-transparent"
          >
            <title>{`${point.label} · ${firstLabel} ${formatValue(point.first)} · ${secondLabel} ${formatValue(point.second)}`}</title>
          </rect>
        ))}
        {ticks.map((index) => (
          <text
            key={index}
            x={x(index)}
            y={height - 6}
            textAnchor={index === 0 ? "start" : index === points.length - 1 ? "end" : "middle"}
            className="fill-text-muted text-2xs"
          >
            {points[index]?.label}
          </text>
        ))}
      </svg>
      <table className="sr-only">
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th scope="col">{dayLabel}</th>
            <th scope="col">{firstLabel}</th>
            <th scope="col">{secondLabel}</th>
          </tr>
        </thead>
        <tbody>
          {points.map((point) => (
            <tr key={point.label}>
              <th scope="row">{point.label}</th>
              <td>{formatValue(point.first)}</td>
              <td>{formatValue(point.second)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}

/** A figure in the inbox's heading: the number over its icon and name. */
export function StatPill({
  value,
  label,
  icon,
  iconName,
}: {
  value: string;
  label: string;
  icon: LucideIcon;
  iconName: string;
}) {
  return (
    <div
      className="flex min-h-pill flex-col items-center justify-center rounded-lg border border-border bg-surface px-5 py-3 shadow-sm"
      data-stat-pill=""
    >
      <span className="wasla-tabular text-2xl leading-none font-bold tracking-tight text-text">
        <bdi>{value}</bdi>
      </span>
      <span className="mt-1 flex items-center gap-2 text-xs leading-normal font-semibold text-text-muted">
        <Icon icon={icon} name={iconName} size={14} className="text-primary" />
        {label}
      </span>
    </div>
  );
}
