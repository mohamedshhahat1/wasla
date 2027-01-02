"use client";

/**
 * The inbox (APP-INBOX-01 .. 03) at three widths (LY-01): from 1024 px the list, the conversation
 * and the customer panel side by side (the panel hideable); from 768 px the list and the
 * conversation, the panel a drawer; below that one step at a time - list, conversation, panel - with
 * the URL tracking the step so Back works. The view lives in the URL's search params; the search
 * term never does.
 */
import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Hourglass, Inbox, Mail, MessageCircle, UserRound } from "lucide-react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";

import { ApiError, unwrap } from "@wasla/api-client";
import { Icon, SidePanel, StatPill } from "@wasla/ui";

import { layoutFor, panelStartsOpen } from "../../lib/inbox/layout";
import { inboxHref, isConversationId, parseView } from "../../lib/inbox/view";
import { refreshInboxLists } from "../../lib/stream-handlers";
import { useUnreadSummary, useWaiting } from "../app/waiting";
import { WaitingList } from "../app/waiting-list";
import { useWorkspace } from "../app/workspace-context";
import { useNumber } from "../customers/shared";
import { useSession } from "../session-provider";
import { ConversationListPane } from "./conversation-list-pane";
import { ConversationPane, useConversation } from "./conversation-pane";
import { CustomerPanelBody } from "./customer-panel";
import { useCodeText } from "./error-text";
import { useInboxCounts } from "./inbox-counts";
import { InboxRuntimeProvider } from "./inbox-runtime";

function useWidth(): number {
  return useSyncExternalStore(
    (notify) => {
      window.addEventListener("resize", notify);
      return () => window.removeEventListener("resize", notify);
    },
    () => window.innerWidth,
    () => 1280,
  );
}

/** LY-02: keep the composer above an on-screen keyboard (visualViewport). */
function useKeyboardInset(): number {
  const [inset, setInset] = useState(0);
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const update = () =>
      setInset(Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop));
    viewport.addEventListener("resize", update);
    viewport.addEventListener("scroll", update);
    return () => {
      viewport.removeEventListener("resize", update);
      viewport.removeEventListener("scroll", update);
    };
  }, []);
  return inset;
}

function Key({ children }: { children: ReactNode }) {
  return (
    <kbd className="inline-flex size-6 items-center justify-center rounded-sm border border-border bg-surface text-text">
      {children}
    </kbd>
  );
}

/** The page's title with its four numbers beside it (from a tablet's width). */
function InboxHeader() {
  const t = useTranslations("app.inbox");
  const number = useNumber();
  const counts = useInboxCounts();
  const unread = useUnreadSummary().data;
  return (
    <header className="flex min-h-pill items-center justify-between gap-5">
      <h1
        id="inbox-list-heading"
        tabIndex={-1}
        className="m-0 text-4xl leading-tight font-bold tracking-tight text-text outline-none lg:text-5xl"
      >
        {t("title")}
      </h1>
      {counts && unread ? (
        <div className="hidden items-center gap-3 md:flex">
          <StatPill
            value={number(unread.unread_messages)}
            label={t("look.statUnread")}
            icon={Mail}
            iconName="Mail"
          />
          <StatPill
            value={counts.waiting}
            label={t("look.statWaiting")}
            icon={Hourglass}
            iconName="Hourglass"
          />
          <StatPill
            value={counts.mine}
            label={t("look.statMine")}
            icon={UserRound}
            iconName="UserRound"
          />
          <StatPill value={counts.open} label={t("look.statOpen")} icon={Inbox} iconName="Inbox" />
        </div>
      ) : null}
    </header>
  );
}

/** Beside the empty middle on a wide screen: who is waiting for an answer. */
function WaitingPane() {
  const t = useTranslations("app.inbox");
  const dash = useTranslations("app.dash");
  const rows = useWaiting().data?.items;
  return (
    <aside
      aria-labelledby="inbox-waiting-heading"
      className="wasla-scroll hidden w-inbox-panel shrink-0 flex-col gap-3 overflow-y-auto rounded-xl border border-border bg-surface p-4 shadow-sm xl:flex"
    >
      <h2 id="inbox-waiting-heading" className="wasla-label m-0 px-2 pt-2 text-text-muted">
        {dash("whatsapp")}
      </h2>
      {rows ? (
        rows.length ? (
          <WaitingList rows={rows} compact />
        ) : (
          <p className="m-0 px-2 text-sm text-text-muted">{dash("waitingNone")}</p>
        )
      ) : null}
      <p className="m-0 mt-auto rounded-lg bg-surface-sunken px-4 py-3 text-xs text-text-muted">
        {t("look.waitingNote")}
      </p>
    </aside>
  );
}

function Screen() {
  const t = useTranslations("app.inbox");
  const params = useParams<{ id?: string }>();
  const search = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const { session } = useSession();
  const { scope } = useWorkspace();
  const width = useWidth();
  const layout = layoutFor(width);
  const inset = useKeyboardInset();
  const view = useMemo(() => parseView(new URLSearchParams(search.toString())), [search]);
  const openId = isConversationId(params.id) ? params.id : null;
  const panelStep = search.get("panel") === "customer";
  const conversation = useConversation(openId);
  const [panelOpen, setPanelOpen] = useState<boolean | null>(null);
  const showPanel = panelOpen ?? panelStartsOpen(width);
  const [drawer, setDrawer] = useState(false);
  const errors = useCodeText();
  const stepHeading = useRef<HTMLHeadingElement | null>(null);

  // Each phone step moves focus to its heading (LY-01).
  useEffect(() => {
    if (layout !== "steps") return;
    const target = panelStep
      ? stepHeading.current
      : openId
        ? document.getElementById("inbox-conversation-heading")
        : document.getElementById("inbox-list-heading");
    target?.focus();
  }, [layout, openId, panelStep]);

  // The conversation on screen when an answer lands, not the one at the press.
  const openNow = useRef(openId);
  useEffect(() => {
    openNow.current = openId;
    return () => {
      openNow.current = null;
    };
  }, [openId]);
  const [unreadError, setUnreadError] = useState<string | null>(null);
  const markUnread = async (id: string) => {
    setUnreadError(null);
    try {
      await unwrap(
        session.api.POST("/api/v1/conversations/{conversation_id}/unread", {
          params: { path: { conversation_id: id } },
        }),
      );
    } catch (error) {
      setUnreadError(errors(error instanceof ApiError ? error.code : null));
      return;
    }
    refreshInboxLists(queryClient, scope);
    if (id === openNow.current) router.push(inboxHref(view));
  };

  const back = () => router.push(inboxHref(view));
  const list = (
    <ConversationListPane
      view={view}
      openId={openId}
      onMarkUnread={(id) => void markUnread(id)}
      problem={unreadError}
    />
  );
  const pane = openId ? (
    <ConversationPane
      key={openId}
      id={openId}
      inView
      onBack={layout === "steps" ? back : null}
      panelShown={layout === "panes" ? showPanel : false}
      onShowPanel={() => {
        if (layout === "panes") setPanelOpen(true);
        else if (layout === "drawer") setDrawer(true);
        else router.push(inboxHref(view, openId, { panel: true }));
      }}
      onClosedUnread={back}
    />
  ) : (
    <div
      className="wasla-dots flex flex-1 flex-col items-center justify-center bg-surface-sunken p-8 text-center"
      data-inbox-pane="empty"
    >
      <span
        aria-hidden="true"
        className="wasla-halo inline-flex size-11 items-center justify-center rounded-xl bg-info-subtle text-primary"
      >
        <Icon icon={MessageCircle} name="MessageCircle" size={32} />
      </span>
      <h2 className="m-0 mt-7 text-2xl font-bold tracking-tight text-text">
        {t("pickConversation")}
      </h2>
      <p className="m-0 mt-3 max-w-form text-control text-text-muted">{t("look.pickBody")}</p>
      <p className="m-0 mt-5 flex items-center gap-2 text-xs text-text-muted" aria-hidden="true">
        <Key>
          <Icon icon={ArrowUp} name="ArrowUp" size={12} />
        </Key>
        <Key>
          <Icon icon={ArrowDown} name="ArrowDown" size={12} />
        </Key>
        {t("look.arrows")}
      </p>
    </div>
  );
  const panelBody = conversation.data ? (
    <CustomerPanelBody conversation={conversation.data} />
  ) : null;

  // The arrow keys walk the list while nothing else has the focus (or a row has it).
  useEffect(() => {
    if (layout === "steps") return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      const focused = document.activeElement;
      const onRow = focused?.closest("[data-conversation-row]");
      if (focused && focused !== document.body && !onRow) return;
      const rows = [...document.querySelectorAll<HTMLElement>("[data-conversation-row]")];
      if (!rows.length) return;
      event.preventDefault();
      const at = rows.findIndex((row) =>
        onRow ? row === onRow : row.getAttribute("aria-current") === "page",
      );
      const to = Math.max(0, Math.min(rows.length - 1, at + (event.key === "ArrowDown" ? 1 : -1)));
      rows[to]?.focus();
      rows[to]?.click();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [layout]);

  return (
    <div className="flex flex-col gap-4">
      {layout === "steps" && openId ? (
        // A phone shows one step at a time; the page is still the inbox to a screen reader.
        <h1 className="sr-only">{t("title")}</h1>
      ) : (
        <InboxHeader />
      )}
      <div
        data-page="inbox"
        data-inbox-layout={layout}
        className={
          layout === "steps"
            ? "flex min-h-inbox flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-sm"
            : "flex min-h-inbox flex-col"
        }
        style={inset ? { paddingBlockEnd: inset } : undefined}
      >
        {layout === "steps" ? (
          !openId ? (
            list
          ) : panelStep ? (
            <section
              aria-labelledby="inbox-panel-heading"
              data-inbox-pane="panel"
              className="flex flex-col gap-5 p-5"
            >
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="sr-only focus:not-sr-only"
                  onClick={() => router.push(inboxHref(view, openId))}
                >
                  {t("back")}
                </button>
                <h2
                  id="inbox-panel-heading"
                  ref={stepHeading}
                  tabIndex={-1}
                  className="m-0 text-lg font-bold text-text outline-none"
                >
                  {t("panel.title")}
                </h2>
              </div>
              {panelBody}
            </section>
          ) : (
            pane
          )
        ) : (
          <div className="flex h-inbox min-h-0 gap-4">
            <div className="flex w-inbox-list shrink-0 flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-sm">
              {list}
            </div>
            <div className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-sm">
              {pane}
            </div>
            {!openId && layout === "panes" ? <WaitingPane /> : null}
            {openId && layout === "panes" && showPanel ? (
              <SidePanel
                title={t("panel.title")}
                variant="pane"
                closeLabel={t("panel.hide")}
                headingId="inbox-panel-heading"
              >
                <button
                  type="button"
                  className="self-start text-sm text-primary underline underline-offset-4"
                  onClick={() => setPanelOpen(false)}
                >
                  {t("panel.hide")}
                </button>
                {panelBody}
              </SidePanel>
            ) : null}
            {openId && layout === "drawer" ? (
              <SidePanel
                title={t("panel.title")}
                variant="drawer"
                open={drawer}
                onOpenChange={setDrawer}
                closeLabel={t("close")}
                headingId="inbox-drawer-heading"
              >
                {panelBody}
              </SidePanel>
            ) : null}
          </div>
        )}
      </div>
    </div>
  );
}

export function InboxScreen() {
  return (
    <InboxRuntimeProvider>
      <Screen />
    </InboxRuntimeProvider>
  );
}
