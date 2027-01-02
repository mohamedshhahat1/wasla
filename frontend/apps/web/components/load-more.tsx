"use client";

import { useTranslations } from "next-intl";
import type { ReactNode } from "react";

import { Button, Spinner, type ButtonProps } from "@wasla/ui";

import { loadMore, type PagedList } from "../lib/load-more";

interface MoreList extends PagedList {
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  isFetchNextPageError: boolean;
}

/** The next page did not come: said where it was asked for; the rows above stay as they are. */
export function MoreFailed({
  list,
}: {
  list: Pick<MoreList, "isFetchNextPageError" | "isFetchingNextPage">;
}) {
  const t = useTranslations("app.home");
  if (!list.isFetchNextPageError || list.isFetchingNextPage) return null;
  return (
    <p role="alert" className="m-0 text-sm font-medium text-danger" data-more-failed="">
      {t("cardError")}
    </p>
  );
}

/** "Load more" under a list; nothing when there is no next page. */
export function LoadMore({
  list,
  children,
  variant = "secondary",
  ...button
}: { list: MoreList; children: ReactNode } & Pick<ButtonProps, "variant" | "className"> & {
    "data-action"?: string;
  }) {
  if (!list.hasNextPage) return null;
  return (
    <div className="flex flex-col items-start gap-2">
      <MoreFailed list={list} />
      <Button
        variant={variant}
        aria-busy={list.isFetchingNextPage || undefined}
        aria-disabled={list.isFetchingNextPage || undefined}
        onClick={() => !list.isFetchingNextPage && void loadMore(list)}
        {...button}
      >
        {list.isFetchingNextPage ? <Spinner /> : null}
        {children}
      </Button>
    </div>
  );
}
