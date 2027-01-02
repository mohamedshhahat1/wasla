"use client";

import { useTranslations } from "next-intl";
import type { ReactNode } from "react";

import { ApiError } from "@wasla/api-client";
import { Button } from "@wasla/ui";

import { nothingToShow } from "../../lib/read-failed";

interface CardQuery {
  isPending: boolean;
  isError: boolean;
  error: unknown;
  data?: unknown;
  refetch: () => unknown;
}

/**
 * A part of the page whose read failed says so, with a way to ask again: an empty list in its place
 * would say there is nothing, and a form waiting for it would stay closed without a word. Draws
 * nothing while the part has something to show.
 */
export function CardFailed({ query }: { query: Omit<CardQuery, "isPending"> }) {
  const t = useTranslations("app");
  if (!nothingToShow(query)) return null;
  const requestId = query.error instanceof ApiError ? query.error.requestId : null;
  return (
    <div className="flex flex-col items-start gap-2" data-card-error="">
      <p className="m-0 text-sm text-text">{t("home.cardError")}</p>
      {requestId ? (
        <p className="m-0 text-xs text-text-muted">
          {t("home.reference")} <bdi>{requestId}</bdi>
        </p>
      ) : null}
      <Button variant="secondary" onClick={() => void query.refetch()}>
        {t("home.retry")}
      </Button>
    </div>
  );
}

/** A card's own loading, error and content; one card failing never blanks the page (HM-01). */
export function CardBody({
  query,
  children,
  framed = false,
}: {
  query: CardQuery;
  children: () => ReactNode;
  /** A card of its own (the stat cards): loading and errors keep the card's frame. */
  framed?: boolean;
}) {
  const t = useTranslations("app");
  const frame = (content: ReactNode) =>
    framed ? (
      <div className="flex flex-col justify-center rounded-xl border border-border bg-surface p-5 shadow-sm">
        {content}
      </div>
    ) : (
      content
    );
  if (query.isPending) {
    return frame(
      <p role="status" className="m-0 text-sm text-text-muted">
        {t("home.loading")}
      </p>,
    );
  }
  if (nothingToShow(query)) return frame(<CardFailed query={query} />);
  return <>{children()}</>;
}
