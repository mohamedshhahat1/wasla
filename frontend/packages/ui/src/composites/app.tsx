"use client";

import { Ellipsis, Moon, Sun, type LucideIcon } from "lucide-react";
import { Popover as PopoverPrimitive } from "radix-ui";
import {
  createContext,
  useContext,
  useRef,
  useState,
  type FocusEvent,
  type ReactNode,
} from "react";

import { cn } from "../cn";
import { Icon } from "../icon";
import { keepFocusTaken } from "../primitives/closing";
import { IconButton } from "../primitives/icon-button";
import { focusRing, popupSurface } from "../primitives/styles";
import { CountBadge } from "./inbox";

/**
 * The signed-in frame (ADR-206, the Tend layout) at three widths. From 1024 px the dark sidebar
 * at the inline start: the wordmark, a section label, the navigation with its sliding pill, the
 * connection's card and the account's row. From 768 px the same column as a rail of icons. On a
 * phone a dark bar floats at the bottom with the first four places and "More", which opens the
 * rest. The top bar floats on the canvas: the search, the clock, the round buttons, "New".
 * Presentational: every word, link and handler comes from the app (SH-01).
 */

/** Lets an entry close the phone's "More" panel when it is followed. */
const MoreContext = createContext<() => void>(() => undefined);

/** For NavList and the app: closes the phone's "More" panel (a no-op on a wide screen). */
export function useCloseNavigation(): () => void {
  return useContext(MoreContext);
}

export interface AppShellProps {
  /** "Skip to content" in the page's language - the first focusable element. */
  skipLabel: string;
  /** The wordmark at the top of the sidebar, with the workspace under it. */
  brand: ReactNode;
  /** The wordmark at the start of the phone's top bar. */
  phoneBrand: ReactNode;
  /** The sidebar's uppercase section label above the navigation ("Workspace"). */
  navSection?: ReactNode;
  /** The top bar's search: a pill on a wide screen, a round button at the end on a phone. */
  search?: ReactNode;
  /** The top bar's inline-end group: the clock, the theme switch, the notices, "New". */
  barEnd?: ReactNode;
  /** The navigation's accessible name ("Main"). */
  navLabel: string;
  /** The navigation list (a NavList). */
  navigation: ReactNode;
  /** The phone's bar: its first places (a NavDock). */
  dock: ReactNode;
  /** "More": the name of the button that opens the rest on a phone, and of its panel. */
  menuLabel: string;
  /** What "More" holds: the other places, the workspace, the account. */
  more: ReactNode;
  /** What the sidebar shows at its bottom: the connection's card, the account's row. */
  sidebarFooter?: ReactNode;
  /** The banner area (a BannerStack); nothing is drawn when absent. */
  banners?: ReactNode;
  /** A quiet line under the page (links, the API's health); never a coloured band. */
  footer?: ReactNode;
  children: ReactNode;
}

const dockItem =
  "relative flex h-dock w-full flex-col items-center justify-center gap-1 rounded-lg px-1 " +
  "text-2xs leading-none font-bold no-underline";

/** The air left between a control and the bar it was scrolled out from under. */
const CLEAR_OF_BAR = 8;

export function AppShell({
  skipLabel,
  brand,
  phoneBrand,
  navSection,
  search,
  barEnd,
  navLabel,
  navigation,
  dock,
  menuLabel,
  more,
  sidebarFooter,
  banners,
  footer,
  children,
}: AppShellProps) {
  const [moreOpen, setMoreOpen] = useState(false);
  const bar = useRef<HTMLElement>(null);
  // A small control can take the keyboard's focus wholly under the phone's bar: WebKit leaves the
  // page where it is because the control is already in the window (WCAG 2.4.11).
  const keepClearOfBar = ({ target }: FocusEvent<HTMLElement>) => {
    const top = bar.current?.getBoundingClientRect();
    if (!top?.height || !target.matches(":focus-visible")) return;
    const box = target.getBoundingClientRect();
    if (box.height > top.top || box.top > top.bottom) return;
    const hidden = box.bottom + CLEAR_OF_BAR - top.top;
    if (hidden > 0) window.scrollBy(0, hidden);
  };
  return (
    <MoreContext.Provider value={() => setMoreOpen(false)}>
      <div className="flex min-h-dvh" data-app-shell="">
        <a
          href="#main"
          className="sr-only focus:not-sr-only focus:fixed focus:start-3 focus:top-3 focus:z-(--z-toast) focus:rounded-full focus:bg-surface-raised focus:px-5 focus:py-3 focus:font-semibold focus:text-primary focus:shadow-lg"
        >
          {skipLabel}
        </a>
        <div
          data-side-nav=""
          data-brand-surface=""
          className="hidden w-rail shrink-0 bg-brand text-on-brand md:block lg:w-nav"
        >
          <div className="wasla-scroll sticky top-0 flex h-dvh flex-col overflow-x-hidden overflow-y-auto px-3 py-5 lg:px-4">
            <div className="flex justify-center px-1 pb-4 lg:justify-start lg:px-3">{brand}</div>
            {navSection ? (
              <p
                className="wasla-label m-0 px-4 pt-2 pb-3 text-on-brand-muted max-lg:sr-only"
                data-nav-section=""
              >
                {navSection}
              </p>
            ) : null}
            <nav aria-label={navLabel} className="flex flex-col">
              {navigation}
            </nav>
            {sidebarFooter ? (
              <div className="mt-auto flex flex-col gap-3 pt-5">{sidebarFooter}</div>
            ) : null}
          </div>
        </div>
        <div className="flex min-w-0 flex-1 flex-col" onFocus={keepClearOfBar}>
          {/* Scrolls with the page (SH-02): it never covers a focused field. */}
          <header data-app-bar="" className="px-gutter pt-4 pb-3 md:pt-6">
            <div className="flex min-h-bar items-center gap-3">
              <div className="flex min-w-0 md:hidden">{phoneBrand}</div>
              {search ? <div className="order-2 flex md:order-none">{search}</div> : null}
              {barEnd ? (
                <div className="ms-auto flex min-w-0 items-center justify-end gap-3">{barEnd}</div>
              ) : null}
            </div>
          </header>
          {banners}
          <main id="main" tabIndex={-1} className="flex-1 px-gutter pt-3 pb-8 outline-none md:pt-4">
            <div className="wasla-rise mx-auto flex w-full max-w-page flex-col gap-5">
              {children}
            </div>
          </main>
          {footer}
          {/* The room the floating bar takes at the end of a phone's page. */}
          <div aria-hidden="true" className="h-12 md:hidden" />
        </div>
        <nav
          ref={bar}
          aria-label={navLabel}
          data-nav-dock=""
          data-brand-surface=""
          className="fixed inset-x-3 bottom-3 z-(--z-sticky) rounded-xl bg-brand p-2 text-on-brand shadow-lg md:hidden"
        >
          <ul className="m-0 flex list-none p-0">
            {dock}
            <li className="min-w-0 flex-1">
              <PopoverPrimitive.Root open={moreOpen} onOpenChange={setMoreOpen}>
                <PopoverPrimitive.Trigger asChild>
                  <button
                    type="button"
                    data-nav-trigger=""
                    className={cn(dockItem, "cursor-pointer text-on-brand", focusRing)}
                  >
                    <Icon icon={Ellipsis} name="Ellipsis" size={18} />
                    {menuLabel}
                  </button>
                </PopoverPrimitive.Trigger>
                <PopoverPrimitive.Portal>
                  <PopoverPrimitive.Content
                    side="top"
                    align="end"
                    sideOffset={12}
                    collisionPadding={8}
                    aria-label={menuLabel}
                    data-nav-sheet=""
                    onCloseAutoFocus={keepFocusTaken}
                    className={cn(
                      popupSurface,
                      "wasla-scroll flex max-h-(--radix-popover-content-available-height) w-notices flex-col gap-1 overflow-y-auto",
                    )}
                  >
                    {more}
                  </PopoverPrimitive.Content>
                </PopoverPrimitive.Portal>
              </PopoverPrimitive.Root>
            </li>
          </ul>
        </nav>
      </div>
    </MoreContext.Provider>
  );
}

export interface NavItem {
  key: string;
  href: string;
  label: string;
  /** What the phone's bar shows, where a place is four letters wide; words of `label`. */
  shortLabel?: string;
  icon: LucideIcon;
  iconName: string;
  current?: boolean;
  /** A count beside the label (FE-4: the Inbox's unread messages, "999+"); none when null. */
  count?: string | null;
  /** What a screen reader hears for the count ("3 unread messages"). */
  countLabel?: string | null;
}

export type NavLinkRender = (props: {
  href: string;
  className: string;
  children: ReactNode;
  "aria-current"?: "page";
  onClick: () => void;
}) => ReactNode;

/** One entry's height plus the gap under it: where the sliding pill sits for entry n. */
const NAV_STEP = "calc(var(--spacing-nav-item) + var(--spacing-1))";

/** An entry's link: the app's router link when given, else a plain anchor. */
function NavLink({
  item,
  className,
  children,
  renderLink,
}: {
  item: NavItem;
  className: string;
  children: ReactNode;
  renderLink?: NavLinkRender | undefined;
}) {
  const close = useCloseNavigation();
  const current = item.current ? { "aria-current": "page" as const } : {};
  if (renderLink) {
    return <>{renderLink({ href: item.href, className, children, onClick: close, ...current })}</>;
  }
  return (
    <a href={item.href} className={className} onClick={close} {...current}>
      {children}
    </a>
  );
}

/**
 * The navigation entries on the dark sidebar: icon and label, the icon alone on the rail (the
 * label stays the link's name). The current entry carries aria-current="page"; a light-blue pill
 * sits behind it and slides to the entry that becomes current (transform only; none under
 * reduced motion).
 */
export function NavList({ items, renderLink }: { items: NavItem[]; renderLink?: NavLinkRender }) {
  const currentIndex = items.findIndex((item) => item.current);
  return (
    <ul className="relative m-0 flex list-none flex-col gap-1 p-0" data-nav-list="">
      {currentIndex >= 0 ? (
        <li
          aria-hidden="true"
          data-nav-pill=""
          className="wasla-nav-pill pointer-events-none absolute inset-x-0 top-0 h-nav-item rounded-nav bg-side-pill"
          style={{ transform: `translateY(calc(${currentIndex} * ${NAV_STEP}))` }}
        />
      ) : null}
      {items.map((item) => (
        <li key={item.key} title={item.label}>
          <NavLink
            item={item}
            renderLink={renderLink}
            className={cn(
              "relative flex min-h-nav-item items-center justify-center gap-4 rounded-nav px-4 text-md font-semibold no-underline lg:justify-start",
              item.current
                ? "text-on-side-pill"
                : "text-on-brand hover:bg-console-hover hover:text-on-brand",
              focusRing,
            )}
          >
            <Icon icon={item.icon} name={item.iconName} size={19} />
            <span className="max-lg:sr-only lg:flex-1">{item.label}</span>
            {item.count ? (
              <span className="max-lg:absolute max-lg:end-0 max-lg:top-0">
                <CountBadge value={item.count} label={item.countLabel ?? null} />
              </span>
            ) : null}
          </NavLink>
        </li>
      ))}
    </ul>
  );
}

/** The phone bar's places: an icon over its label, the current one on the light-blue pill. */
export function NavDock({ items, renderLink }: { items: NavItem[]; renderLink?: NavLinkRender }) {
  return (
    <>
      {items.map((item) => (
        <li key={item.key} className="min-w-0 flex-1">
          <NavLink
            item={item}
            renderLink={renderLink}
            className={cn(
              dockItem,
              item.current ? "bg-side-pill text-on-side-pill" : "text-on-brand",
              focusRing,
            )}
          >
            <span className="relative">
              <Icon icon={item.icon} name={item.iconName} size={18} />
              {item.count ? (
                <span className="absolute start-4 -top-3">
                  <CountBadge value={item.count} label={item.countLabel ?? null} />
                </span>
              ) : null}
            </span>
            {/* Read out by its whole name, the same one as on a wide screen. */}
            {item.shortLabel ? <span className="sr-only">{item.label}</span> : null}
            <span
              className="max-w-full truncate leading-tight"
              aria-hidden={item.shortLabel ? true : undefined}
            >
              {item.shortLabel ?? item.label}
            </span>
          </NavLink>
        </li>
      ))}
    </>
  );
}

/** The places that do not fit the phone's bar, as rows of its "More" panel. */
export function NavMore({ items, renderLink }: { items: NavItem[]; renderLink?: NavLinkRender }) {
  return (
    <ul className="m-0 flex list-none flex-col p-0" data-nav-more="">
      {items.map((item) => (
        <li key={item.key}>
          <NavLink
            item={item}
            renderLink={renderLink}
            className={cn(
              "flex min-h-target items-center gap-3 rounded-sm px-3 text-md font-semibold text-text no-underline",
              item.current && "bg-secondary-subtle",
              focusRing,
            )}
          >
            <Icon icon={item.icon} name={item.iconName} size={16} />
            {item.label}
          </NavLink>
        </li>
      ))}
    </ul>
  );
}

/**
 * The card at the bottom of the sidebar (the template's "WhatsApp connected"): an icon in a round
 * well, a bold line and a quieter one. Words carry the state, never the colour alone.
 */
export function SidebarCard({
  icon,
  iconName,
  title,
  detail,
  tone = "neutral",
  href,
  renderLink,
}: {
  icon: LucideIcon;
  iconName: string;
  title: ReactNode;
  detail?: ReactNode;
  /** `ok` puts the green dot on the icon (it means connected). */
  tone?: "ok" | "neutral";
  href?: string;
  renderLink?: NavLinkRender;
}) {
  const close = useCloseNavigation();
  const className = cn(
    "flex items-center gap-3 rounded-lg text-on-brand no-underline max-lg:justify-center lg:bg-console-hover lg:px-4 lg:py-3",
    focusRing,
  );
  const children = (
    <>
      <span
        aria-hidden="true"
        className="relative inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-console text-on-brand"
      >
        <Icon icon={icon} name={iconName} size={18} />
        {tone === "ok" ? (
          <span className="absolute end-0 bottom-0 size-3 rounded-full border-2 border-brand bg-success-on-brand" />
        ) : null}
      </span>
      <span className="flex min-w-0 flex-col gap-1 max-lg:sr-only">
        <span className="text-xs leading-tight font-bold text-on-brand">{title}</span>
        {detail ? <span className="truncate text-xs text-on-brand-muted">{detail}</span> : null}
      </span>
    </>
  );
  return (
    <div data-sidebar-card={tone}>
      {href && renderLink ? (
        renderLink({ href, className, children, onClick: close })
      ) : (
        <div className={className}>{children}</div>
      )}
    </div>
  );
}

/**
 * The light / dark switch in the top bar: a round raised button whose icon shows the theme it
 * switches to; `aria-pressed` says whether the dark theme is on.
 */
export function ThemeToggle({
  dark,
  label,
  onToggle,
}: {
  dark: boolean;
  /** "Dark theme" - the button's name; aria-pressed carries on / off. */
  label: string;
  onToggle: () => void;
}) {
  return (
    <IconButton
      icon={dark ? Sun : Moon}
      iconName={dark ? "Sun" : "Moon"}
      label={label}
      tone="raised"
      aria-pressed={dark}
      data-theme-toggle=""
      onClick={onToggle}
    />
  );
}
