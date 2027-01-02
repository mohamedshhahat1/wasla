"use client";

import { Check, Ellipsis, Moon, Smartphone, Sun } from "lucide-react";
import NextLink from "next/link";
import { useRouter } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { dirOf, isLocale } from "@wasla/i18n";
import { Avatar, Button, cn, ConfirmDialog, Icon, Popover, linkClasses } from "@wasla/ui";

import { saveLocaleInOrder } from "../../lib/account/locale";
import { useTheme, type ThemeSetting } from "../../lib/use-theme";
import { FormAlert } from "../auth/form-alert";
import { LanguageSwitcher } from "../language-switcher";
import { useSession } from "../session-provider";

const THEMES = [
  { value: "light", icon: Sun, iconName: "Sun" },
  { value: "dark", icon: Moon, iconName: "Moon" },
  { value: "system", icon: Smartphone, iconName: "Smartphone" },
] as const satisfies readonly { value: ThemeSetting; icon: typeof Sun; iconName: string }[];

/**
 * The account menu (SH-04): who is signed in, in which workspace and as which role, the language,
 * Sign out and Sign out everywhere (FE-2's flows, unchanged), and the way to the account page
 * (FE-7, HM7-01), for every role.
 */
export function AccountMenu({
  workspaceName,
  roleLabel,
  surface = "sidebar",
}: {
  workspaceName: string;
  roleLabel: string;
  /** On the dark sidebar, or in the phone's "More" panel. */
  surface?: "sidebar" | "panel";
}) {
  const t = useTranslations("app");
  const auth = useTranslations("auth");
  const common = useTranslations("common");
  const { session, profile } = useSession();
  const requested = useLocale();
  const locale = isLocale(requested) ? requested : "en";
  const dir = dirOf(locale);
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const { setting, choose } = useTheme();
  if (!profile) return null;
  const name = profile.full_name || profile.email;

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Popover
        dir={dir}
        side="top"
        panel="menu"
        label={t("account.label")}
        open={menuOpen}
        onOpenChange={setMenuOpen}
        trigger={
          <button
            type="button"
            data-account-trigger=""
            className={cn(
              "flex min-h-dock w-full cursor-pointer items-center gap-3 rounded-nav text-start focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus",
              surface === "sidebar"
                ? "text-on-brand hover:bg-console-hover max-lg:justify-center lg:px-3"
                : "px-3 text-text hover:bg-secondary-subtle",
            )}
          >
            <Avatar name={name} />
            <span
              className={cn(
                "flex min-w-0 flex-1 flex-col",
                surface === "sidebar" && "max-lg:sr-only",
              )}
            >
              <span className="sr-only">{t("account.label")}: </span>
              <span className="truncate text-md leading-tight font-strong">
                <bdi>{name}</bdi>
              </span>
              <span
                className={cn(
                  "truncate text-xs",
                  surface === "sidebar" ? "text-on-brand-muted" : "text-text-muted",
                )}
              >
                {roleLabel}
              </span>
            </span>
            <span className={surface === "sidebar" ? "max-lg:hidden" : undefined}>
              <Icon icon={Ellipsis} name="Ellipsis" size={18} />
            </span>
          </button>
        }
      >
        <div className="flex flex-col gap-4 p-3" data-account-menu="">
          <div className="flex flex-col gap-1">
            <p className="m-0 text-md font-semibold text-text">
              {t.rich("account.signedInAs", { name: () => <bdi>{name}</bdi> })}
            </p>
            <p className="m-0 text-sm text-text-muted">
              <bdi>{profile.email}</bdi>
            </p>
            <p className="m-0 text-sm text-text-muted">
              {t.rich("account.workspaceRole", {
                workspace: () => <bdi>{workspaceName}</bdi>,
                role: () => <span>{roleLabel}</span>,
              })}
            </p>
          </div>
          <div className="flex flex-wrap gap-x-5 gap-y-1">
            <NextLink
              href="/settings/account"
              className={linkClasses("text-md")}
              onClick={() => setMenuOpen(false)}
              data-account-settings=""
            >
              {t("account.settings")}
            </NextLink>
            <NextLink
              href="/workspaces"
              className={linkClasses("text-md")}
              onClick={() => setMenuOpen(false)}
            >
              {t("switcher.all")}
            </NextLink>
          </div>
          <div
            className="flex flex-col border-y border-border py-3"
            role="group"
            aria-label={t("theme.label")}
          >
            {THEMES.map((option) => (
              <button
                key={option.value}
                type="button"
                aria-pressed={setting === option.value}
                onClick={() => choose(option.value)}
                className="flex min-h-target cursor-pointer items-center gap-3 rounded-sm px-3 text-start text-md font-semibold text-text hover:bg-secondary-subtle focus-visible:outline-2 focus-visible:outline-focus"
              >
                <Icon icon={option.icon} name={option.iconName} size={16} />
                <span className="flex-1">{t(`theme.${option.value}Choice`)}</span>
                {setting === option.value ? <Icon icon={Check} name="Check" size={16} /> : null}
              </button>
            ))}
          </div>
          <div className="flex flex-col gap-2">
            <p className="m-0 text-sm font-medium text-text">{t("account.language")}</p>
            <LanguageSwitcher
              current={locale}
              label={common("languageLabel")}
              beforeSubmit={(chosen) =>
                saveLocaleInOrder(() =>
                  session.api.PATCH("/api/v1/auth/me", { body: { locale: chosen } }),
                )
              }
            />
          </div>
          <FormAlert error={error} />
          <div className="flex flex-wrap gap-3 border-t border-border pt-4">
            <Button
              variant="secondary"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await session.signOut();
                  router.replace("/login");
                })
              }
            >
              {auth("home.signOut")}
            </Button>
            <Button
              variant="danger"
              disabled={busy}
              onClick={() => {
                // The menu closes first and the dialog opens once it has left the page: a dialog
                // over a popover still fading out is never read or scanned half-transparent.
                setMenuOpen(false);
                setError(null);
                const openWhenGone = () => {
                  if (document.querySelector("[data-account-menu]")) {
                    requestAnimationFrame(openWhenGone);
                  } else {
                    setConfirmOpen(true);
                  }
                };
                requestAnimationFrame(openWhenGone);
              }}
            >
              {auth("home.signOutEverywhere")}
            </Button>
          </div>
        </div>
      </Popover>
      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title={auth("home.signOutEverywhereTitle")}
        description={auth("home.signOutEverywhereBody")}
        confirmationText={profile.email}
        confirmationLabel={auth.rich("home.signOutEverywhereConfirm", {
          email: () => <bdi>{profile.email}</bdi>,
        })}
        confirmLabel={auth("home.signOutEverywhere")}
        cancelLabel={auth("cancel")}
        closeLabel={common("close")}
        busy={busy}
        problem={<FormAlert error={error} />}
        onConfirm={() =>
          void run(async () => {
            await session.signOutEverywhere();
            router.replace("/login");
          })
        }
      />
    </>
  );
}
