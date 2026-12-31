"""The transactional email this product can send. A closed vocabulary.

Every template is code in this module: there is no user-supplied template, no
template-by-name lookup outside the enum, and no way for a caller to add a
header or a recipient through a variable. Three rules hold for all of them:

**Every variable is escaped.** Values are HTML-escaped into the HTML body and
placed verbatim only in the plain-text body. Nothing caller-influenced
reaches a subject - subjects are constants.

**Every link is built here.** From `APP_PUBLIC_URL` plus a fixed path, with
the token URL-encoded into the query. A template variable can never redirect
a link somewhere else, because no variable is ever a URL.

**Transactional only.** These exist because an account or a workspace needs
to be told something. There is no marketing template and no unsubscribe
link - a security notice is not something to opt out of, and the day a
marketing email exists it must be a different system with different consent.
"""

from __future__ import annotations

import html
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from urllib.parse import urlencode

from app.shared.text.locales import DEFAULT_LOCALE, SUPPORTED_LOCALES


class EmailTemplate(StrEnum):
    """Everything the product knows how to say by email."""

    WORKSPACE_INVITATION = "workspace_invitation"
    PASSWORD_RESET = "password_reset"  # noqa: S105 - a template name
    PASSWORD_CHANGED = "password_changed"  # noqa: S105 - a template name
    REGISTRATION_ATTEMPT = "registration_attempt"
    SESSIONS_REVOKED = "sessions_revoked"
    ACCOUNT_DISABLED = "account_disabled"
    ACCOUNT_ENABLED = "account_enabled"
    # The account was closed, by the person who owned it or by platform
    # staff. Its own template rather than a reuse of the suspension notice,
    # because the two differ in the only way the reader cares about: one can
    # be undone by contacting support and this one cannot.
    ACCOUNT_DELETED = "account_deleted"
    # Proving control of the address on an account
    # (docs/EMAIL_VERIFICATION.md). The only template whose secret is meant to
    # be read and retyped rather than clicked.
    EMAIL_VERIFICATION = "email_verification"
    INVOICE_ISSUED = "invoice_issued"
    TRIAL_EXPIRED = "trial_expired"
    SUBSCRIPTION_CANCELLED = "subscription_cancelled"
    # Service stopped because a bill went unpaid past the grace period
    # (ADR-061). Its own template rather than a reuse of the cancellation
    # notice, because the two say opposite things about who decided and about
    # what the reader should do next.
    SUBSCRIPTION_SUSPENDED = "subscription_suspended"
    # The capacity-reduction lifecycle (ENT-14): a change ahead that will not
    # hold every connection, the grace beginning at the boundary, and the
    # warning before the automatic fallback disables anything.
    CHANNEL_CAPACITY_SCHEDULED = "channel_capacity_scheduled"
    CHANNEL_CAPACITY_REDUCTION_STARTED = "channel_capacity_reduction_started"
    CHANNEL_CAPACITY_REDUCTION_WARNING = "channel_capacity_reduction_warning"


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    subject: str
    text: str
    html: str


# Constants, deliberately: a subject travels in a header, and the way to be
# certain nothing caller-influenced reaches a header is for no variable to.
_SUBJECTS: Final[dict[EmailTemplate, str]] = {
    EmailTemplate.WORKSPACE_INVITATION: "You have been invited to a workspace on Wasla",
    EmailTemplate.PASSWORD_RESET: "Reset your Wasla password",
    EmailTemplate.PASSWORD_CHANGED: "Your Wasla password was changed",
    EmailTemplate.REGISTRATION_ATTEMPT: "A registration was attempted with your Wasla email",
    EmailTemplate.SESSIONS_REVOKED: "You were signed out of every Wasla session",
    EmailTemplate.ACCOUNT_DISABLED: "Your Wasla account has been suspended",
    EmailTemplate.ACCOUNT_ENABLED: "Your Wasla account has been restored",
    EmailTemplate.ACCOUNT_DELETED: "Your Wasla account has been closed",
    # Constant, and in particular *not* the code. A subject line is the one
    # part of a message that shows up on a lock screen, in a notification
    # preview and in somebody else's shoulder-surfing line of sight.
    EmailTemplate.EMAIL_VERIFICATION: "Verify your email address for Wasla",
    EmailTemplate.INVOICE_ISSUED: "Your Wasla invoice is ready",
    EmailTemplate.TRIAL_EXPIRED: "Your Wasla trial has ended",
    EmailTemplate.SUBSCRIPTION_CANCELLED: "Your Wasla subscription has been cancelled",
    EmailTemplate.SUBSCRIPTION_SUSPENDED: "Your Wasla workspace has been suspended",
    EmailTemplate.CHANNEL_CAPACITY_SCHEDULED: "Your Wasla plan change will hold fewer channels",
    EmailTemplate.CHANNEL_CAPACITY_REDUCTION_STARTED: (
        "Choose which Wasla channel connections to keep"
    ),
    EmailTemplate.CHANNEL_CAPACITY_REDUCTION_WARNING: (
        "Wasla will choose your channel connections in two days"
    ),
}

_REQUIRED_KEYS: Final[dict[EmailTemplate, frozenset[str]]] = {
    EmailTemplate.WORKSPACE_INVITATION: frozenset({"workspace_name", "token"}),
    EmailTemplate.PASSWORD_RESET: frozenset({"token"}),
    EmailTemplate.PASSWORD_CHANGED: frozenset(),
    EmailTemplate.REGISTRATION_ATTEMPT: frozenset(),
    EmailTemplate.SESSIONS_REVOKED: frozenset(),
    EmailTemplate.ACCOUNT_DISABLED: frozenset(),
    EmailTemplate.ACCOUNT_ENABLED: frozenset(),
    EmailTemplate.ACCOUNT_DELETED: frozenset(),
    # Two keys and no more. Not the account id, not the workspace, not the
    # address itself - a message proving control of an inbox does not need to
    # tell that inbox anything about the account it belongs to.
    EmailTemplate.EMAIL_VERIFICATION: frozenset({"code", "expires_minutes"}),
    EmailTemplate.INVOICE_ISSUED: frozenset(
        {"amount_due", "currency", "period_start", "period_end"}
    ),
    EmailTemplate.TRIAL_EXPIRED: frozenset({"workspace_name"}),
    EmailTemplate.SUBSCRIPTION_CANCELLED: frozenset({"workspace_name"}),
    EmailTemplate.SUBSCRIPTION_SUSPENDED: frozenset({"workspace_name", "amount_due", "currency"}),
    EmailTemplate.CHANNEL_CAPACITY_SCHEDULED: frozenset(
        {"workspace_name", "effective_at", "capacity", "active", "grace_days"}
    ),
    EmailTemplate.CHANNEL_CAPACITY_REDUCTION_STARTED: frozenset(
        {"workspace_name", "grace_ends_at", "capacity", "active"}
    ),
    EmailTemplate.CHANNEL_CAPACITY_REDUCTION_WARNING: frozenset(
        {"workspace_name", "grace_ends_at"}
    ),
}


_FOOTER_EN: Final = "This is a transactional message from Wasla about your account or workspace."

# Where each linked template points, for every language. English builds its
# own links inline below; the translated texts share these.
_LINKS: Final[dict[EmailTemplate, tuple[str, str]]] = {
    EmailTemplate.WORKSPACE_INVITATION: ("/invitations/accept", "token"),
    EmailTemplate.PASSWORD_RESET: ("/reset-password", "token"),
}


def _checked_locale(locale: str) -> str:
    """A language the product speaks, or ValueError - never a silent fallback."""
    if locale not in SUPPORTED_LOCALES:
        raise ValueError(f"unsupported email locale: {locale!r}")
    return locale


def subject_for(template: EmailTemplate, locale: str = DEFAULT_LOCALE) -> str:
    if _checked_locale(locale) == DEFAULT_LOCALE:
        return _SUBJECTS[template]
    from app.modules.notifications.services.email_translations import TRANSLATIONS

    return TRANSLATIONS[locale][template].subject


def _link(public_url: str, path: str, **params: str) -> str:
    """A link to the product's own frontend, and nowhere else.

    The origin is configuration and the path is a literal in this module, so
    the only variable part is the URL-encoded query - which is how an emailed
    link stays incapable of pointing anywhere a caller chose.
    """
    base = public_url.rstrip("/")
    if not base:
        raise ValueError("public_url is required to render an email link")
    query = urlencode(params)
    return f"{base}{path}?{query}" if query else f"{base}{path}"


def _layout(
    title: str,
    paragraphs: list[str],
    link: tuple[str, str] | None,
    *,
    lang: str = DEFAULT_LOCALE,
    footer: str = _FOOTER_EN,
) -> str:
    """One HTML shape for every message: readable, accessible, unbranded-plain.

    Table-free and inline-styled because email clients are what they are. The
    paragraphs arrive already escaped; this function adds no variable content
    of its own.
    """
    body = "".join(
        f'<p style="margin:0 0 16px 0;font-size:15px;line-height:1.6;color:#1f2933;">{p}</p>'
        for p in paragraphs
    )
    button = ""
    if link is not None:
        href, label = link
        button = (
            f'<p style="margin:24px 0;"><a href="{html.escape(href, quote=True)}" '
            'style="background:#1f6feb;color:#ffffff;text-decoration:none;'
            'padding:12px 20px;border-radius:6px;font-size:15px;display:inline-block;">'
            f"{html.escape(label)}</a></p>"
        )
    direction = ' dir="rtl"' if lang == "ar" else ""
    return (
        f'<!DOCTYPE html><html lang="{lang}"{direction}><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title></head>"
        '<body style="margin:0;padding:0;background:#f5f7fa;">'
        '<div role="article" aria-roledescription="email" '
        'style="max-width:560px;margin:0 auto;padding:32px 24px;'
        'font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;">'
        f'<h1 style="font-size:18px;margin:0 0 20px 0;color:#111827;">{html.escape(title)}</h1>'
        f"{body}{button}"
        '<p style="margin:24px 0 0 0;font-size:12px;color:#6b7280;">'
        f"{html.escape(footer)}</p>"
        "</div></body></html>"
    )


def render(
    template: EmailTemplate,
    context: Mapping[str, str],
    *,
    public_url: str,
    locale: str = DEFAULT_LOCALE,
) -> RenderedEmail:
    """Render one message, refusing an incomplete context.

    Raises ValueError rather than rendering around a hole: a reset email
    without its token is not a degraded email, it is a broken promise, and
    the outbox worker records the refusal as a permanent failure of that row.
    """
    missing = sorted(_REQUIRED_KEYS[template] - set(context))
    if missing:
        raise ValueError(f"template {template.value} is missing context keys: {', '.join(missing)}")
    if _checked_locale(locale) != DEFAULT_LOCALE:
        return _render_translated(template, context, public_url=public_url, locale=locale)
    subject = _SUBJECTS[template]

    if template is EmailTemplate.WORKSPACE_INVITATION:
        workspace = context["workspace_name"]
        link = _link(public_url, "/invitations/accept", token=context["token"])
        text = (
            f'You have been invited to join the workspace "{workspace}" on Wasla.\n\n'
            f"Accept the invitation:\n{link}\n\n"
            "The invitation expires in 7 days and can be used once. If you were not "
            "expecting it, ignore this message and nothing will happen."
        )
        html_body = _layout(
            subject,
            [
                "You have been invited to join the workspace "
                f"<strong>{html.escape(workspace)}</strong> on Wasla.",
                "The invitation expires in 7 days and can be used once. If you were "
                "not expecting it, ignore this message and nothing will happen.",
            ],
            (link, "Accept the invitation"),
        )
    elif template is EmailTemplate.PASSWORD_RESET:
        link = _link(public_url, "/reset-password", token=context["token"])
        text = (
            "A password reset was requested for your Wasla account.\n\n"
            f"Reset your password:\n{link}\n\n"
            "The link expires in 30 minutes and can be used once. If you did not "
            "request it, ignore this message - your password has not changed. "
            "Wasla will never ask for your password by email."
        )
        html_body = _layout(
            subject,
            [
                "A password reset was requested for your Wasla account.",
                "The link expires in 30 minutes and can be used once. If you did "
                "not request it, ignore this message - your password has not "
                "changed. Wasla will never ask for your password by email.",
            ],
            (link, "Reset your password"),
        )
    elif template is EmailTemplate.REGISTRATION_ATTEMPT:
        text = (
            "Someone attempted to register a Wasla account with this email address. "
            "You already have an account, and nothing about it was changed.\n\n"
            "If this was you, sign in or use password reset from the Wasla sign-in page. "
            "If it was not, you can ignore this notice."
        )
        html_body = _layout(
            subject,
            [
                "Someone attempted to register a Wasla account with this email address. "
                "You already have an account, and nothing about it was changed.",
                "If this was you, sign in or use password reset from the Wasla sign-in "
                "page. If it was not, you can ignore this notice.",
            ],
            None,
        )
    elif template is EmailTemplate.PASSWORD_CHANGED:
        text = (
            "The password on your Wasla account was just changed, and every open "
            "session was signed out.\n\n"
            "If this was you, nothing further is needed. If it was not, reset your "
            "password immediately from the sign-in page and contact support."
        )
        html_body = _layout(
            subject,
            [
                "The password on your Wasla account was just changed, and every "
                "open session was signed out.",
                "If this was you, nothing further is needed. If it was not, reset "
                "your password immediately from the sign-in page and contact support.",
            ],
            None,
        )
    elif template is EmailTemplate.SESSIONS_REVOKED:
        text = (
            "Every session on your Wasla account was just signed out.\n\n"
            "If this was you, sign in again to continue. If it was not, change "
            "your password from the sign-in page immediately."
        )
        html_body = _layout(
            subject,
            [
                "Every session on your Wasla account was just signed out.",
                "If this was you, sign in again to continue. If it was not, change "
                "your password from the sign-in page immediately.",
            ],
            None,
        )
    elif template is EmailTemplate.ACCOUNT_DISABLED:
        text = (
            "Your Wasla account has been suspended by platform staff and every "
            "session was signed out.\n\n"
            "If you believe this is a mistake, contact support."
        )
        html_body = _layout(
            subject,
            [
                "Your Wasla account has been suspended by platform staff and every "
                "session was signed out.",
                "If you believe this is a mistake, contact support.",
            ],
            None,
        )
    elif template is EmailTemplate.ACCOUNT_ENABLED:
        text = (
            "Your Wasla account has been restored.\n\n"
            "Sessions from before the suspension remain signed out; sign in again "
            "to continue."
        )
        html_body = _layout(
            subject,
            [
                "Your Wasla account has been restored.",
                "Sessions from before the suspension remain signed out; sign in "
                "again to continue.",
            ],
            None,
        )
    elif template is EmailTemplate.ACCOUNT_DELETED:
        # Says what is gone and what is not. A person who did this themselves
        # wants to know their workspaces were not taken down with them; a person
        # who did not needs to be told plainly that it cannot be undone from a
        # sign-in page, because that is where they will try first.
        text = (
            "Your Wasla account has been closed and every session was signed "
            "out.\n\n"
            "You can no longer sign in with this address, including through "
            "Google. Workspaces you belonged to were not deleted, and their "
            "other members are unaffected.\n\n"
            "If you did not do this, contact support immediately."
        )
        html_body = _layout(
            subject,
            [
                "Your Wasla account has been closed and every session was signed out.",
                "You can no longer sign in with this address, including through "
                "Google. Workspaces you belonged to were not deleted, and their "
                "other members are unaffected.",
                "If you did not do this, contact support immediately.",
            ],
            None,
        )
    elif template is EmailTemplate.EMAIL_VERIFICATION:
        code = context["code"]
        minutes = context["expires_minutes"]
        # No link, and that is the point. Every other secret-bearing template
        # here builds a URL; a code in a URL is a code in browser history, in a
        # `Referer` header and in whatever proxy logged the request. This one is
        # text to be read and retyped.
        text = (
            "Use this code to verify your email address on Wasla:\n\n"
            f"    {code}\n\n"
            f"The code expires in {minutes} minutes and can be used once. Enter "
            "it in the tab you started from. Wasla will never ask you to send "
            "this code to anyone, by email, message or phone.\n\n"
            "If you did not request this, ignore this message. Nothing on your "
            "account has changed."
        )
        html_body = _layout(
            subject,
            [
                "Use this code to verify your email address on Wasla:",
                '<strong style="font-size:28px;letter-spacing:6px;'
                f'font-family:monospace;color:#111827;">{html.escape(code)}</strong>',
                f"The code expires in {html.escape(minutes)} minutes and can be "
                "used once. Enter it in the tab you started from. Wasla will "
                "never ask you to send this code to anyone, by email, message or "
                "phone.",
                "If you did not request this, ignore this message. Nothing on "
                "your account has changed.",
            ],
            None,
        )
    elif template is EmailTemplate.INVOICE_ISSUED:
        amount = f"{context['amount_due']} {context['currency']}"
        period = f"{context['period_start']} to {context['period_end']}"
        text = (
            f"An invoice for your Wasla workspace is ready: {amount} for the "
            f"period {period}.\n\n"
            "Sign in to your workspace to view it. This message contains no "
            "payment link - Wasla never asks you to pay through a link in an email."
        )
        html_body = _layout(
            subject,
            [
                "An invoice for your Wasla workspace is ready: "
                f"<strong>{html.escape(amount)}</strong> for the period "
                f"{html.escape(period)}.",
                "Sign in to your workspace to view it. This message contains no "
                "payment link - Wasla never asks you to pay through a link in an "
                "email.",
            ],
            None,
        )
    elif template is EmailTemplate.TRIAL_EXPIRED:
        workspace = context["workspace_name"]
        text = (
            f'The trial for your workspace "{workspace}" on Wasla has ended.\n\n'
            "Sign in and choose a plan to continue where you left off."
        )
        html_body = _layout(
            subject,
            [
                "The trial for your workspace "
                f"<strong>{html.escape(workspace)}</strong> on Wasla has ended.",
                "Sign in and choose a plan to continue where you left off.",
            ],
            None,
        )
    elif template is EmailTemplate.SUBSCRIPTION_SUSPENDED:
        workspace = context["workspace_name"]
        amount = f"{context['amount_due']} {context['currency']}"
        text = (
            f'Your workspace "{workspace}" on Wasla has been suspended because '
            f"an invoice of {amount} is still unpaid.\n\n"
            "Your data is retained and nothing has been deleted. Sign in and "
            "settle the outstanding invoice to restore service. This message "
            "contains no payment link - Wasla never asks you to pay through a "
            "link in an email."
        )
        html_body = _layout(
            subject,
            [
                f"Your workspace <strong>{html.escape(workspace)}</strong> on "
                "Wasla has been suspended because an invoice of "
                f"<strong>{html.escape(amount)}</strong> is still unpaid.",
                "Your data is retained and nothing has been deleted. Sign in "
                "and settle the outstanding invoice to restore service.",
                "This message contains no payment link - Wasla never asks you "
                "to pay through a link in an email.",
            ],
            None,
        )
    elif template is EmailTemplate.CHANNEL_CAPACITY_SCHEDULED:
        workspace = context["workspace_name"]
        effective = context["effective_at"]
        capacity, active = context["capacity"], context["active"]
        grace_days = context["grace_days"]
        text = (
            f'The plan change scheduled for your workspace "{workspace}" on Wasla takes '
            f"effect on {effective}. It holds {capacity} channel connections, and "
            f"{active} are connected now.\n\n"
            "Nothing changes until then. Sign in to choose which connections to keep; "
            f"if you do not, you will have {grace_days} days from that date to choose."
        )
        html_body = _layout(
            subject,
            [
                "The plan change scheduled for your workspace "
                f"<strong>{html.escape(workspace)}</strong> on Wasla takes effect on "
                f"{html.escape(effective)}. It holds {html.escape(capacity)} channel "
                f"connections, and {html.escape(active)} are connected now.",
                "Nothing changes until then. Sign in to choose which connections to "
                f"keep; if you do not, you will have {html.escape(grace_days)} days from "
                "that date to choose.",
            ],
            None,
        )
    elif template is EmailTemplate.CHANNEL_CAPACITY_REDUCTION_STARTED:
        workspace = context["workspace_name"]
        ends = context["grace_ends_at"]
        capacity, active = context["capacity"], context["active"]
        text = (
            f'Your workspace "{workspace}" on Wasla now holds {capacity} channel '
            f"connections, and {active} are connected.\n\n"
            f"Every connection keeps working until {ends}. Sign in and choose which "
            "to keep before then; the others will be disabled, never deleted, and "
            "you can enable one again whenever a slot is free. If nobody chooses, "
            "Wasla keeps the oldest."
        )
        html_body = _layout(
            subject,
            [
                f"Your workspace <strong>{html.escape(workspace)}</strong> on Wasla now "
                f"holds {html.escape(capacity)} channel connections, and "
                f"{html.escape(active)} are connected.",
                f"Every connection keeps working until {html.escape(ends)}. Sign in and "
                "choose which to keep before then; the others will be disabled, never "
                "deleted, and you can enable one again whenever a slot is free.",
                "If nobody chooses, Wasla keeps the oldest.",
            ],
            None,
        )
    elif template is EmailTemplate.CHANNEL_CAPACITY_REDUCTION_WARNING:
        workspace = context["workspace_name"]
        ends = context["grace_ends_at"]
        text = (
            f"On {ends} Wasla will choose which channel connections your workspace "
            f'"{workspace}" keeps: the oldest, and only channels its plan includes.\n\n'
            "Sign in before then to choose yourself. Nothing is ever deleted."
        )
        html_body = _layout(
            subject,
            [
                f"On {html.escape(ends)} Wasla will choose which channel connections "
                f"your workspace <strong>{html.escape(workspace)}</strong> keeps: the "
                "oldest, and only channels its plan includes.",
                "Sign in before then to choose yourself. Nothing is ever deleted.",
            ],
            None,
        )
    else:  # EmailTemplate.SUBSCRIPTION_CANCELLED
        workspace = context["workspace_name"]
        text = (
            f'The subscription for your workspace "{workspace}" on Wasla has '
            "been cancelled.\n\n"
            "Your data is retained; sign in and choose a plan at any time to "
            "continue."
        )
        html_body = _layout(
            subject,
            [
                "The subscription for your workspace "
                f"<strong>{html.escape(workspace)}</strong> on Wasla has been "
                "cancelled.",
                "Your data is retained; sign in and choose a plan at any time to " "continue.",
            ],
            None,
        )

    return RenderedEmail(subject=subject, text=text, html=html_body)


def _render_translated(
    template: EmailTemplate,
    context: Mapping[str, str],
    *,
    public_url: str,
    locale: str,
) -> RenderedEmail:
    """One message in ar / fr / tr, from `email_translations` (FEB-09).

    The same three rules as English: the subject is a constant, every value is
    escaped into the HTML (and isolated in `<bdi>`, so an address or a name
    keeps its own direction inside Arabic), and every link is built by `_link`.
    """
    from app.modules.notifications.services.email_translations import CHROME, TRANSLATIONS

    translation = TRANSLATIONS[locale][template]
    keys = _REQUIRED_KEYS[template]
    plain = {key: context[key] for key in keys}
    marked = {
        key: (
            f"<bdi><strong>{html.escape(context[key])}</strong></bdi>"
            if key == "workspace_name"
            else f"<bdi>{html.escape(context[key])}</bdi>"
        )
        for key in keys
    }
    link: tuple[str, str] | None = None
    if template in _LINKS:
        path, param = _LINKS[template]
        if translation.link_label is None:
            raise ValueError(f"template {template.value} has no {locale} link label")
        link = (_link(public_url, path, **{param: context[param]}), translation.link_label)

    text_parts: list[str] = []
    html_parts: list[str] = []
    for paragraph in translation.paragraphs:
        if paragraph == "{code}":
            text_parts.append(f"    {plain['code']}")
            html_parts.append(
                '<strong dir="ltr" style="font-size:28px;letter-spacing:6px;'
                f'font-family:monospace;color:#111827;">{html.escape(plain["code"])}</strong>'
            )
            continue
        text_parts.append(paragraph.format(**plain))
        html_parts.append(paragraph.format(**marked))
    if link is not None:
        text_parts.insert(1, f"{link[1]}:\n{link[0]}")
    return RenderedEmail(
        subject=translation.subject,
        text="\n\n".join(text_parts),
        html=_layout(
            translation.subject,
            html_parts,
            link,
            lang=locale,
            footer=CHROME[locale].footer,
        ),
    )
