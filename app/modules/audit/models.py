"""Who did what, to what, and when.

An audit log answers questions after the fact, usually hostile ones: who
disconnected that number, who let this person into the workspace, who marked
that invoice paid. Three properties make it able to.

**It is append-only and nothing may edit it.** There is no update path and no
`updated_at`. A log somebody can rewrite answers nothing.

**It records what was true at the time.** The actor's email and the target's
description are copied onto the row, not joined for. A person who is deleted,
renamed or removed from a workspace must not make last quarter's entry
unreadable — and a row that says "user 8f3c… did something to lead 91ab…" is
useless precisely when it is needed.

**A platform action is logged exactly like a workspace one.** `tenant_id` is
nullable because a platform administrator acts across workspaces rather than
inside one, and the platform owner is explicitly not exempt (claude.md §8).

What it is *not* is an analytics event. `analytics_events` counts things for a
dashboard and is derived where possible (ADR-028); this records deliberate acts
by people, is never derived, and is kept when the thing it describes is gone.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import DateTime, ForeignKey, Index, String, event, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.database.base import Base, UUIDPrimaryKeyMixin
from app.shared.database.enum_types import _enum_type, ordered_type_ddl

MAX_ACTOR_LABEL_LENGTH: Final = 320
MAX_TARGET_LABEL_LENGTH: Final = 200
MAX_ACTION_LENGTH: Final = 80


class AuditActorKind(StrEnum):
    """Who performed the action.

    `SYSTEM` covers a worker acting on its own schedule - a subscription the
    sweep expired, an invoice it issued. Those are recorded because "nobody did
    this, time did" is a real and useful answer to "who cancelled my plan".
    """

    USER = "user"
    PLATFORM_STAFF = "platform_staff"
    SYSTEM = "system"
    # An AI agent acting inside a conversation. Kept apart from `SYSTEM`, which
    # is the scheduler acting on its own clock: "an agent decided this" and "a
    # sweep decided this" are different answers to "who did this", and the first
    # is the one an incident review filters on after a prompt-injection report.
    #
    # The model never chooses this value. It is written by the tool handler from
    # the server-built `ToolContext`, so a compromised model cannot present
    # itself as a user or as platform staff.
    AGENT = "agent"


class AuditAction(StrEnum):
    """What was done.

    A closed vocabulary rather than free text, because an audit log is read by
    filtering it. Free-text actions become a dozen spellings of the same event
    and a search that silently misses half of them.

    Deliberately narrow: only actions somebody could be *asked about later*.
    Reading a page is not audited - it would bury the entries that matter under
    a million that do not, and it is the wrong tool for that question anyway.

    The exception is at the bottom of this list and is argued there: platform
    staff reading *across* workspaces. What makes those different is not that
    they are reads, it is whose data they are - and there are a handful of such
    people making a handful of requests a day, so the volume argument above
    does not apply to them (ADR-095).

    Where a family of outcomes shares one question - "did this verification
    fail, and why" - the family gets one action and the outcome travels in
    `meta`. Splitting it into a member per reason would grow this enum without
    making any query easier to write.
    """

    # Access to a workspace
    MEMBER_INVITED = "member_invited"
    INVITATION_REVOKED = "invitation_revoked"
    INVITATION_ACCEPTED = "invitation_accepted"
    # Withdrawing and restoring access (ADR-038). `MEMBER_LEFT` is separate
    # from `MEMBER_REMOVED` on purpose: "who threw them out" and "they walked"
    # are different answers to the same question, and collapsing them would
    # make an administrator look responsible for somebody else's decision.
    MEMBER_REMOVED = "member_removed"
    MEMBER_LEFT = "member_left"
    MEMBER_REINSTATED = "member_reinstated"
    # Between member and administrator, never to or from owner (FEB-42).
    MEMBER_ROLE_CHANGED = "member_role_changed"

    # The account itself, and the sessions it holds (ADR-036). Platform-level
    # rather than workspace-level: an account is a global identity, so disabling
    # one reaches every workspace that person belongs to. Recorded with no
    # tenant, which is what makes them visible in the platform trail.
    USER_DISABLED = "user_disabled"
    USER_ENABLED = "user_enabled"
    # Somebody was given, or lost, authority over the whole platform (ADR-094).
    # The most consequential grant in the system - it reaches every workspace -
    # and it is made by an operator with database access rather than through
    # any HTTP route, which is exactly why it has to leave a trail. `meta`
    # carries the role and the role it replaced.
    PLATFORM_ROLE_GRANTED = "platform_role_granted"
    PLATFORM_ROLE_REVOKED = "platform_role_revoked"
    USER_SESSIONS_REVOKED = "user_sessions_revoked"
    # An identity was tombstoned and can never authenticate again. One action
    # for both routes that reach it, because `actor_kind` already separates
    # them: `PLATFORM_STAFF` is an administrator closing somebody's account,
    # `USER` is that person closing their own. Splitting the enum instead would
    # add a label carrying information the row already holds, and would make
    # "when was this identity destroyed" a two-value query.
    #
    # Not a variant of `USER_DISABLED`. Disabling is reversible and `USER_ENABLED`
    # is the entry that undoes it; this has no counterpart and never will, and a
    # trail that reported an irreversible act with a reversible label would be
    # answering the wrong question during the one review that asks it.
    USER_DELETED = "user_deleted"
    # Somebody proved control of an already-linked Google identity in order to
    # authorise a high-risk action (docs/GOOGLE_OAUTH.md). Recorded because it
    # is a credential check that stands in for a password, and "what proved this
    # deletion" is the question asked afterwards. Carries the purpose it was
    # granted for and never the proof itself.
    ACCOUNT_REAUTHENTICATED = "account_reauthenticated"
    # The name of an event, not a credential. Nothing here ever holds one.
    PASSWORD_CHANGED = "password_changed"  # noqa: S105
    # A reset token from the email flow was consumed and the password replaced
    # (ADR-042). Only completion is audited: the request is unauthenticated,
    # so recording it would let anyone write into a stranger's trail, and its
    # volume would bury the entries that matter.
    PASSWORD_RESET_COMPLETED = "password_reset_completed"  # noqa: S105
    # A refresh token that had already been spent was presented again
    # (ADR-039). The most security-relevant entry in this vocabulary: it is
    # either a leak being replayed or a client bug, and the first is worth
    # waking somebody for. The token itself is never recorded - only that a
    # replay happened and what the version was raised to.
    REFRESH_TOKEN_REUSED = "refresh_token_reused"  # noqa: S105

    # Proving control of the address on an account
    # (docs/EMAIL_VERIFICATION.md). Unlike a password reset, the request half
    # *is* audited: sending requires a session, so nobody can write into a
    # stranger's trail by asking, and "who asked for a code" is a real question
    # when an address turns out to be wrong.
    EMAIL_VERIFICATION_REQUESTED = "email_verification_requested"
    # A code was accepted and `users.email_verified_at` was set. Grants
    # nothing: this records an account-integrity fact, not a privilege change.
    EMAIL_VERIFIED = "email_verified"
    # A code was rejected. `meta["reason"]` separates a wrong code from an
    # expired one, an exhausted challenge, a superseded one, a malformed
    # submission and a refused rate limit - one action, because they are all
    # answers to "why did verification not work", and a burst of them against
    # one account is the signal worth alerting on whatever the reason says.
    EMAIL_VERIFICATION_FAILED = "email_verification_failed"

    # Opening a session with a password (ADR-036, docs/AUTH.md).
    #
    # An earlier version of this comment argued that password login belonged
    # outside the vocabulary while Google login belonged inside it, on the
    # grounds that a federated login has a third party to ask about and a
    # password login is self-evidenced. The asymmetry it produced is the
    # problem: "who signed in to this account, and when" was answerable for
    # federated sessions and not for password ones, and during an incident the
    # trail is the artefact people reach for. The metric
    # `wasla_auth_security_events_total{event="login"}` counts these in
    # aggregate, which is the wrong shape for a question about one account.
    #
    # Recorded with no tenant, like the other account-level actions: a session
    # is opened against a global identity, and which workspace it happens to
    # select afterwards is not what this entry is about.
    LOGIN_SUCCEEDED = "login_succeeded"
    # A password login that was refused, and `meta["reason"]` says which
    # refusal: a wrong password, an account that has been disabled or closed,
    # or an address whose account has no password at all.
    #
    # **Written only when the refusal names an account.** An address nobody has
    # registered leaves a metric and a log line and no row, for the reason
    # `GOOGLE_LOGIN_FAILED` gives below: this endpoint is unauthenticated, so a
    # row anybody can cause is a way to flood a trail that colleagues have to
    # read, and there is no account to attribute it to in any case. What that
    # costs is the ability to see spraying against addresses that do not exist,
    # which is what the login-failure metric and its alert are for.
    LOGIN_FAILED = "login_failed"

    # Signing in through an external issuer, and attaching one to an account
    # (docs/GOOGLE_OAUTH.md).
    #
    # Kept separate from `LOGIN_SUCCEEDED` rather than folded into it with a
    # `method` in `meta`. A federated login means somebody *else* vouched for
    # the person, and "which issuer let someone into my account, and when" is
    # exactly the question asked after a Google account turns out to have been
    # compromised - so it is worth being able to filter for on its own.
    GOOGLE_LOGIN_SUCCEEDED = "google_login_succeeded"
    # Recorded only when the refusal names an account: a disabled user, or an
    # address that already belongs to somebody who must link Google explicitly.
    # A bad signature, a stale nonce, an unknown key or a failed code exchange
    # get a log line and no row - the callback is unauthenticated, so an audit
    # write a stranger can trigger is a way to flood a trail that colleagues
    # have to read. `meta["reason"]` carries which refusal it was.
    GOOGLE_LOGIN_FAILED = "google_login_failed"
    # Something new can now open this account. The archetypal audit question,
    # and the reason linking is authenticated: the actor is always known.
    GOOGLE_IDENTITY_LINKED = "google_identity_linked"
    # An authenticated attempt to attach an identity that was refused -
    # typically because the Google account already belongs to somebody else.
    # Worth a row even though the caller learns almost nothing from the
    # response: the *other* account's owner may later want to know that
    # somebody tried, and that is a question only the trail can answer.
    GOOGLE_IDENTITY_LINK_FAILED = "google_identity_link_failed"
    # Detaching an issuer. Recorded because it changes how an account can be
    # opened, and because it is the step before an account becomes
    # password-only - or unreachable, which the service refuses.
    GOOGLE_IDENTITY_UNLINKED = "google_identity_unlinked"

    # What an AI agent did on its own initiative (ADR-052, docs/AI_AGENTS.md).
    #
    # Recorded because these are mutations nobody typed. A colleague can be
    # asked why they moved a conversation; an agent cannot, so the trail is the
    # only account of what it did - and after a prompt-injection report, "which
    # conversations did the agent act in, and when" is the first question.
    #
    # Ordinary inference is deliberately absent from this vocabulary. A row per
    # reply would bury the mutations in traffic and turn the audit log into a
    # second, worse copy of the message table. Only acts that change state are
    # here.
    #
    # Every one is written *after* the mutation has succeeded. A refused tool
    # call, a rejected argument or a conversation a colleague had already taken
    # over leaves no row, so the trail cannot report an action that did not
    # happen.
    AGENT_HANDOFF_REQUESTED = "agent_handoff_requested"
    AGENT_LEAD_RECORDED = "agent_lead_recorded"
    AGENT_FOLLOW_UP_SCHEDULED = "agent_follow_up_scheduled"

    # Who decided what an agent is *able* to do (TOOL-13). These are not agent
    # actions - a person takes them - and they were the one privileged
    # configuration change in the product that wrote no row, although every
    # comparable one does: workspace suspension, number release, model
    # configuration. "Who gave this agent the ability to hand conversations
    # over, to write leads, to message customers, and when" is the first
    # question after a prompt-injection report, and it was unanswerable.
    #
    # The tool's name and the state it was left in; never the grant's stored
    # settings, which are a payload rather than a decision.
    AGENT_TOOL_GRANTED = "agent_tool_granted"
    AGENT_TOOL_REVOKED = "agent_tool_revoked"

    # Who owns a customer conversation, and who decided (CRM-05,
    # docs/CRM.md). "Who took this customer from whom, and when" had no answer:
    # takeover and release left only an analytics count with no previous state,
    # and assignment, close and reopen left nothing at all.
    #
    # Written by the winner of a real transition and by nobody else. A request
    # that changed nothing - taking over a conversation a colleague already
    # owns, assigning it to the person who has it - and a writer that lost a
    # race to a newer one leave no row, so the trail never reports a change
    # that did not happen. `actor_kind` says whether a person, an agent or the
    # system decided, and `meta["source"]` separates a sentiment escalation from
    # the platform's own fallbacks inside `SYSTEM`.
    #
    # `meta` carries the conversation, the previous and new mode, the previous
    # and new assignee, the source and whether a reason was given. Never the
    # reason's text: it is a sentence about a customer, it stays on the
    # conversation row, and this trail answers "who and when", not "what was
    # said" - the same line the agent's own handoff entry already draws.
    CONVERSATION_TAKEN_OVER = "conversation_taken_over"
    CONVERSATION_RELEASED_TO_AI = "conversation_released_to_ai"
    CONVERSATION_ASSIGNED = "conversation_assigned"
    CONVERSATION_REASSIGNED = "conversation_reassigned"
    CONVERSATION_UNASSIGNED = "conversation_unassigned"
    CONVERSATION_CLOSED = "conversation_closed"
    CONVERSATION_REOPENED = "conversation_reopened"

    # The channel a business talks to its customers through
    WHATSAPP_ACCOUNT_CONNECTED = "whatsapp_account_connected"
    WHATSAPP_ACCOUNT_DISABLED = "whatsapp_account_disabled"
    WHATSAPP_ACCOUNT_ENABLED = "whatsapp_account_enabled"
    # The claim on a number was given up, freeing it for another workspace to
    # prove and claim (ADR-037). Distinct from disabling, which keeps it.
    WHATSAPP_ACCOUNT_RELEASED = "whatsapp_account_released"
    # Control of a number already held was proven to Meta (ADR-041). The entry
    # that closes out a row claimed before proof existed, and the one an
    # operator reads to show that a legacy number has since been established.
    WHATSAPP_ACCOUNT_VERIFIED = "whatsapp_account_verified"

    # Money
    SUBSCRIPTION_STARTED = "subscription_started"
    SUBSCRIPTION_PLAN_CHANGED = "subscription_plan_changed"
    SUBSCRIPTION_CANCELLED = "subscription_cancelled"
    SUBSCRIPTION_RESUMED = "subscription_resumed"
    PAYMENT_RECORDED = "payment_recorded"
    # Somebody asked a processor to give a customer their money back. Kept
    # apart from `PAYMENT_RECORDED` because it is the one billing action that
    # moves money *out*, and "who authorised this refund" is the question the
    # log exists to answer.
    PAYMENT_REFUND_REQUESTED = "payment_refund_requested"
    # The processor confirmed it. Separate from the request because the two can
    # be days apart, and because a request that is never confirmed is exactly
    # the state worth being able to find.
    PAYMENT_REFUNDED = "payment_refunded"
    # The plan that payment had bought was taken back with it (ADR-096). Kept
    # apart from `SUBSCRIPTION_PLAN_CHANGED` because the two answer different
    # questions: that one says a customer chose something, and this one says
    # the platform withdrew a grant whose settlement was reversed. Reading a
    # downgrade to the free plan without it would look like the customer's own
    # decision, which is precisely the confusion an audit trail exists to
    # prevent.
    SUBSCRIPTION_PLAN_WITHDRAWN = "subscription_plan_withdrawn"
    INVOICE_VOIDED = "invoice_voided"
    # A renewal went unpaid long enough that the workspace was marked behind.
    SUBSCRIPTION_PAST_DUE = "subscription_past_due"
    # And unpaid long enough after that to stop being served (ADR-061). Kept
    # apart from `SUBSCRIPTION_CANCELLED` because this is the platform's
    # decision rather than the customer's, and an investigation asking "did
    # they leave or did we cut them off" must be able to tell the two apart.
    SUBSCRIPTION_SUSPENDED = "subscription_suspended"
    # A terminal subscription brought back by a purchase the customer chose to
    # make after it ended (BILL-01). Kept apart from `SUBSCRIPTION_PLAN_CHANGED`
    # because "the platform took money from an ended subscription" and "a
    # customer came back" must be told apart by whoever reads the trail.
    SUBSCRIPTION_REACTIVATED = "subscription_reactivated"
    # A plan change waiting for the period to end - a downgrade, an operator's
    # change, a cohort migration reaching this subscription - and its removal.
    SUBSCRIPTION_PLAN_CHANGE_SCHEDULED = "subscription_plan_change_scheduled"
    SUBSCRIPTION_SCHEDULED_CHANGE_CANCELLED = "subscription_scheduled_change_cancelled"
    # Service granted or restored without money, by an operator, with a reason
    # (spec: complimentary grant). Never a payment.
    SUBSCRIPTION_COMPLIMENTARY_GRANT = "subscription_complimentary_grant"
    # A workspace owner asked for money back. The request moves nothing; the
    # platform decides and `PAYMENT_REFUND_REQUESTED` records the decision.
    PAYMENT_REFUND_REVIEW_REQUESTED = "payment_refund_review_requested"
    # The plan catalogue (BILL-12). Every change to what the platform sells is
    # an operator's decision about every future customer's bill, and "who
    # changed the Pro price, from what, and why" must have one answer.
    BILLING_PLAN_CREATED = "billing_plan_created"
    BILLING_PLAN_UPDATED = "billing_plan_updated"
    BILLING_PLAN_VERSION_CREATED = "billing_plan_version_created"
    BILLING_PLAN_ACTIVATED = "billing_plan_activated"
    BILLING_PLAN_DEACTIVATED = "billing_plan_deactivated"
    BILLING_PLAN_DELETED = "billing_plan_deleted"
    BILLING_PLAN_MIGRATION_SCHEDULED = "billing_plan_migration_scheduled"
    # An operator asked the provider what became of a payment, and what that
    # inquiry resolved (BILL-09). Nothing here can charge anybody; the entries
    # exist so a recovered payment is attributable.
    BILLING_RECONCILIATION_STARTED = "billing_reconciliation_started"
    BILLING_RECONCILIATION_RESOLVED = "billing_reconciliation_resolved"
    BILLING_INCIDENT_RESOLVED = "billing_incident_resolved"
    # Custom plans (ADR-113): a plan written for one workspace, its versions,
    # and putting that workspace on it now or at its next renewal.
    BILLING_CUSTOM_PLAN_CREATED = "billing_custom_plan_created"
    BILLING_CUSTOM_PLAN_VERSION_CREATED = "billing_custom_plan_version_created"
    BILLING_CUSTOM_PLAN_ASSIGNED = "billing_custom_plan_assigned"
    BILLING_CUSTOM_PLAN_ASSIGNMENT_SCHEDULED = "billing_custom_plan_assignment_scheduled"
    # Custom plan offers (ADR-114): offered by the platform, accepted (a
    # checkout opened) or declined by the customer, activated only by a
    # settled payment, withdrawn by staff, or expired by the sweep.
    BILLING_CUSTOM_PLAN_OFFERED = "billing_custom_plan_offered"
    BILLING_CUSTOM_PLAN_OFFER_ACCEPTED = "billing_custom_plan_offer_accepted"
    BILLING_CUSTOM_PLAN_OFFER_DECLINED = "billing_custom_plan_offer_declined"
    BILLING_CUSTOM_PLAN_OFFER_ACTIVATED = "billing_custom_plan_offer_activated"
    BILLING_CUSTOM_PLAN_OFFER_CANCELLED = "billing_custom_plan_offer_cancelled"
    BILLING_CUSTOM_PLAN_OFFER_EXPIRED = "billing_custom_plan_offer_expired"
    # Plan prices (ADR-116): a price published for a version - monthly or
    # yearly, standard or custom - and a price retired from new sales.
    BILLING_PLAN_PRICE_CREATED = "billing_plan_price_created"
    BILLING_PLAN_PRICE_RETIRED = "billing_plan_price_retired"
    # Top-ups (ADR-113): the catalogue, a customer's purchase from checkout to
    # grant to expiry, an operator's complimentary grant, and the operator's
    # decision after a refund.
    BILLING_TOPUP_CREATED = "billing_topup_created"
    BILLING_TOPUP_UPDATED = "billing_topup_updated"
    BILLING_TOPUP_ACTIVATED = "billing_topup_activated"
    BILLING_TOPUP_DEACTIVATED = "billing_topup_deactivated"
    BILLING_TOPUP_DELETED = "billing_topup_deleted"
    BILLING_TOPUP_CHECKOUT_CREATED = "billing_topup_checkout_created"
    BILLING_TOPUP_PAYMENT_SETTLED = "billing_topup_payment_settled"
    BILLING_TOPUP_GRANTED = "billing_topup_granted"
    BILLING_TOPUP_EXPIRED = "billing_topup_expired"
    BILLING_TOPUP_CANCELLED = "billing_topup_cancelled"
    BILLING_TOPUP_PLATFORM_GRANTED = "billing_topup_platform_granted"
    BILLING_TOPUP_REFUND_REVIEWED = "billing_topup_refund_reviewed"

    # The workspace itself (docs/AUTHORIZATION.md).
    #
    # These are the acts that create, reshape and end a customer's whole
    # tenancy, and every one of them is recorded *with* a tenant, so they are
    # readable from the workspace's own trail as well as the platform's - a
    # customer asking "who suspended us, and when" is asking about their
    # workspace, not about the platform.
    #
    # `WORKSPACE_CREATED` is here despite being routine, because it is the row
    # that dates a tenancy and names the person who opened it; a workspace whose
    # origin cannot be established is a problem during a billing dispute and
    # during an abuse report alike.
    WORKSPACE_CREATED = "workspace_created"
    # Only security-relevant metadata changes are recorded. Renaming a workspace
    # is not audited; changing its address is, because a slug is how invitations,
    # links and support tickets name it, and a silent change makes every one of
    # those point somewhere else.
    WORKSPACE_UPDATED = "workspace_updated"
    # Ownership moved from one person to another. The most consequential act
    # available inside a workspace - it is the authority that can delete the
    # workspace, remove any member and move billing - so it is recorded with
    # both parties in `meta`, and neither of them merely as an id.
    WORKSPACE_OWNERSHIP_TRANSFERRED = "workspace_ownership_transferred"
    # Platform staff stopped, and restarted, a workspace's service. Kept apart
    # from `SUBSCRIPTION_SUSPENDED`, which is the billing sweep deciding an
    # invoice has gone unpaid: these are a person's decision about a customer,
    # and an investigation that could not tell "we stopped serving them" from
    # "their card failed" would reach the wrong conclusion about both.
    WORKSPACE_SUSPENDED = "workspace_suspended"
    WORKSPACE_RESTORED = "workspace_restored"
    # The workspace was tombstoned by its owner. Deliberately outlives what it
    # describes: `audit_logs.tenant_id` is `SET NULL` rather than `CASCADE`
    # precisely so that a workspace being removed cannot take the record of who
    # removed it, and `target_label` carries the slug so the entry stays
    # readable when nothing joins to it any more.
    WORKSPACE_DELETED = "workspace_deleted"
    # Platform staff put an ownerless workspace back under somebody's control
    # (docs/RUNBOOK.md). Its own action rather than a reuse of
    # `WORKSPACE_OWNERSHIP_TRANSFERRED`, because the two answer different
    # questions: a transfer is a customer handing their business to a colleague,
    # and this is the platform reaching into a customer's roster - which is the
    # rarer act, the more sensitive one, and the one an audit review filters for.
    WORKSPACE_OWNERSHIP_REPAIRED = "workspace_ownership_repaired"
    # A deleted workspace's operational data was erased after its retention
    # window (ADR-098). Distinct from `WORKSPACE_DELETED`, which is the moment
    # access stopped: this is the moment the data stopped existing, and "when
    # was this actually erased" is the question a retention enquiry asks.
    WORKSPACE_PURGED = "workspace_purged"

    # Writing to many customers at once
    CAMPAIGN_SCHEDULED = "campaign_scheduled"
    CAMPAIGN_CANCELLED = "campaign_cancelled"
    # Composition, the audience and a pause - by a person or by the system
    # when the workspace stopped being served (CMP-14, CMP-02). 0102.
    CAMPAIGN_CREATED = "campaign_created"
    CAMPAIGN_AUDIENCE_SET = "campaign_audience_set"
    CAMPAIGN_PAUSED = "campaign_paused"
    # A file uploaded for a campaign's template header (HM-02). 0107.
    CAMPAIGN_HEADER_MEDIA_UPLOADED = "campaign_header_media_uploaded"
    # A workspace's campaign settings - its quiet hours - changed (TZ-03), and
    # a live campaign that began waiting by itself: quiet hours, the daily
    # limit, the per-contact cap (LIM-04, FREQ-01). Once per transition, never
    # per batch. 0109.
    CAMPAIGN_SETTINGS_UPDATED = "campaign_settings_updated"
    CAMPAIGN_WAITING = "campaign_waiting"
    # The campaigns page (PG-02 .. PG-05): a draft edited (the names of the
    # fields only), duplicated (from / to), deleted (id and name kept); and
    # the system's own ends of a campaign, once per transition. 0115.
    CAMPAIGN_UPDATED = "campaign_updated"
    CAMPAIGN_DUPLICATED = "campaign_duplicated"
    CAMPAIGN_DELETED = "campaign_deleted"
    CAMPAIGN_COMPLETED = "campaign_completed"
    CAMPAIGN_FAILED = "campaign_failed"
    # A test sent to an admin's own contact (PG-09) and a recipient list
    # exported as CSV (PG-14): the contact's id and the row count, never the
    # rows. 0115.
    CAMPAIGN_TEST_SENT = "campaign_test_sent"
    CAMPAIGN_RECIPIENTS_EXPORTED = "campaign_recipients_exported"
    # Platform staff entered Meta's rate card, and made one the active card
    # (COST-01). Platform actions: no workspace. 0119.
    RATE_CARD_UPLOADED = "rate_card_uploaded"
    RATE_CARD_ACTIVATED = "rate_card_activated"
    # A workspace's automatic follow-up settings changed, old and new
    # (FUS-01); a person stopped a conversation's follow-ups (FUS-09). 0122.
    FOLLOW_UP_SETTINGS_UPDATED = "follow_up_settings_updated"
    FOLLOW_UP_STOPPED_BY_PERSON = "follow_up_stopped_by_person"

    # What the agents are allowed to say (RAG-17, docs/RAG.md).
    #
    # A document in the knowledge base is stated to customers as the business's
    # own fact, so "who added this refund policy, and when" and "who removed the
    # price list the agent was quoting yesterday" are exactly the questions an
    # audit trail is for. `meta` carries the knowledge base, the source type and
    # the generation - never the document's text or its title, which are the
    # workspace's content rather than a record of an act.
    KNOWLEDGE_BASE_CREATED = "knowledge_base_created"
    KNOWLEDGE_DOCUMENT_SUBMITTED = "knowledge_document_submitted"
    KNOWLEDGE_DOCUMENT_DELETED = "knowledge_document_deleted"
    # A person, or an operator's stale-embedding sweep, asked for a new index.
    KNOWLEDGE_DOCUMENT_REINDEX_REQUESTED = "knowledge_document_reindex_requested"
    # Indexing ended terminally - a rejected key, a model that does not exist, a
    # document past a limit, a retry budget spent. Written by the system, once
    # per failed generation, so "why did this document stop updating" has an
    # answer beyond the current row.
    KNOWLEDGE_DOCUMENT_INDEXING_FAILED = "knowledge_document_indexing_failed"
    # A document's content replaced by a new version, which serves once it is
    # indexed (RQ-06); and a resubmission or replacement that changed only the
    # title, filename or media type (RQ-09). `meta` never carries the text.
    KNOWLEDGE_DOCUMENT_REPLACED = "knowledge_document_replaced"
    KNOWLEDGE_DOCUMENT_METADATA_UPDATED = "knowledge_document_metadata_updated"
    # A knowledge base renamed, or deleted with what it held (FX-2.4).
    KNOWLEDGE_BASE_UPDATED = "knowledge_base_updated"
    KNOWLEDGE_BASE_DELETED = "knowledge_base_deleted"
    # A workspace's retrieval switches changed (G9): re-rank, grounding,
    # pre-retrieval and the rest. `meta` carries the switches and values.
    KNOWLEDGE_SETTINGS_UPDATED = "knowledge_settings_updated"
    # An embedding-model switch moved (RQ-25): `meta.step` is started, flipped,
    # retired or cancelled, `meta.space` the space it concerns. An operator
    # command, recorded as the system.
    KNOWLEDGE_EMBEDDING_SWITCH = "knowledge_embedding_switch"

    # A member gave a customer a name, changed it or took it away (FEB-19).
    # `meta` holds the previous and the new value.
    CONTACT_RENAMED = "contact_renamed"

    # Platform staff reading across workspaces (ADR-095). The one place this
    # vocabulary records a *read*, and the exception is argued rather than
    # assumed: ordinary reads are not audited because a row per page view would
    # bury the acts that matter, but these are a different act. A workspace
    # administrator reading their own inbox is looking at their own business; a
    # platform administrator reading the estate is looking at somebody else's,
    # and "who looked at our workspace, and when" is a question a customer is
    # entitled to have answered.
    #
    # Three values rather than one, because they are three different amounts of
    # access and an investigation filters on which. The entries name the class
    # of data reached and never the data - no search string, no workspace name,
    # no address, no customer content. See `PlatformAccessAudit`.
    PLATFORM_OVERVIEW_READ = "platform_overview_read"
    PLATFORM_WORKSPACES_READ = "platform_workspaces_read"
    PLATFORM_AUDIT_LOG_READ = "platform_audit_log_read"
    # The billing control plane (BILL-12): plans, subscriptions, invoices,
    # payments, reconciliation and incidents across workspaces.
    PLATFORM_BILLING_READ = "platform_billing_read"

    # A colleague opened a customer's file, or sent one (MEDIA-17, PD-MEDIA-06).
    # Audited because a customer's photographs, voice notes and documents are
    # the most personal data a workspace holds, and "who looked at this, and
    # when" is asked after the fact. Only a person's act is recorded - the media
    # worker reading a file to understand it is not a colleague accessing it.
    # `meta` carries internal identifiers only: the conversation, message and
    # file ids. Never the filename, the storage key, a URL, the caption, the
    # transcript or the file.
    MEDIA_DOWNLOADED = "media_downloaded"
    MEDIA_SENT = "media_sent"

    # A connection on a channel other than WhatsApp was connected, enabled,
    # disabled or released through the neutral connection service (ENT-07,
    # ADR-131). A WhatsApp number keeps its own `whatsapp_account_*` actions.
    # `meta` carries the channel and, for a disable, why - never a credential.
    CHANNEL_CONNECTION_CONNECTED = "channel_connection_connected"
    CHANNEL_CONNECTION_ENABLED = "channel_connection_enabled"
    CHANNEL_CONNECTION_DISABLED = "channel_connection_disabled"
    CHANNEL_CONNECTION_RELEASED = "channel_connection_released"

    # The capacity-reduction lifecycle (ENT-14, ENT-15): a reduction opened at a
    # boundary, resolved - by an owner, automatically, or because capacity came
    # back - and an owner's selection saved ahead of a boundary. Each disable
    # it causes is its own `*_disabled` entry naming the reduction.
    CHANNEL_CAPACITY_REDUCTION_OPENED = "channel_capacity_reduction_opened"
    CHANNEL_CAPACITY_REDUCTION_RESOLVED = "channel_capacity_reduction_resolved"
    CHANNEL_CAPACITY_SELECTION_SAVED = "channel_capacity_selection_saved"

    # A platform grant taken back before it ended (PLAT-G1, ADR-132): the
    # grant stops counting at once; any capacity it leaves short goes through
    # the reduction lifecycle above, never a disable of its own.
    BILLING_TOPUP_GRANT_WITHDRAWN = "billing_topup_grant_withdrawn"


AUDIT_ACTOR_KIND_TYPE = _enum_type(AuditActorKind, name="audit_actor_kind")
# The order production holds the labels in: the order the migrations added
# them, which is not the order the class groups them in (DB-015).
AUDIT_ACTION_DATABASE_ORDER: Final[tuple[str, ...]] = (
    "member_invited",
    "invitation_revoked",
    "invitation_accepted",
    "whatsapp_account_connected",
    "whatsapp_account_disabled",
    "whatsapp_account_enabled",
    "subscription_started",
    "subscription_plan_changed",
    "subscription_cancelled",
    "subscription_resumed",
    "payment_recorded",
    "invoice_voided",
    "campaign_scheduled",
    "campaign_cancelled",
    "whatsapp_account_released",
    "member_removed",
    "member_left",
    "member_reinstated",
    "refresh_token_reused",
    "whatsapp_account_verified",
    "password_reset_completed",
    "email_verification_requested",
    "email_verified",
    "email_verification_failed",
    "payment_refund_requested",
    "payment_refunded",
    "subscription_past_due",
    "google_login_succeeded",
    "google_login_failed",
    "google_identity_linked",
    "google_identity_link_failed",
    "google_identity_unlinked",
    "agent_handoff_requested",
    "agent_lead_recorded",
    "agent_follow_up_scheduled",
    "subscription_suspended",
    "platform_role_granted",
    "platform_role_revoked",
    "platform_overview_read",
    "platform_workspaces_read",
    "platform_audit_log_read",
    "subscription_plan_withdrawn",
    "password_changed",
    "user_disabled",
    "user_enabled",
    "user_sessions_revoked",
    "user_deleted",
    "workspace_created",
    "workspace_updated",
    "workspace_ownership_transferred",
    "workspace_suspended",
    "workspace_restored",
    "workspace_deleted",
    "workspace_ownership_repaired",
    "workspace_purged",
    "account_reauthenticated",
    "login_succeeded",
    "login_failed",
    "knowledge_base_created",
    "knowledge_document_submitted",
    "knowledge_document_deleted",
    "knowledge_document_reindex_requested",
    "knowledge_document_indexing_failed",
    "agent_tool_granted",
    "agent_tool_revoked",
    "media_downloaded",
    "media_sent",
    "conversation_taken_over",
    "conversation_released_to_ai",
    "conversation_assigned",
    "conversation_reassigned",
    "conversation_unassigned",
    "conversation_closed",
    "conversation_reopened",
    "subscription_reactivated",
    "subscription_plan_change_scheduled",
    "subscription_scheduled_change_cancelled",
    "subscription_complimentary_grant",
    "payment_refund_review_requested",
    "billing_plan_created",
    "billing_plan_updated",
    "billing_plan_version_created",
    "billing_plan_activated",
    "billing_plan_deactivated",
    "billing_plan_deleted",
    "billing_plan_migration_scheduled",
    "billing_reconciliation_started",
    "billing_reconciliation_resolved",
    "billing_incident_resolved",
    "platform_billing_read",
    "billing_custom_plan_created",
    "billing_custom_plan_version_created",
    "billing_custom_plan_assigned",
    "billing_custom_plan_assignment_scheduled",
    "billing_topup_created",
    "billing_topup_updated",
    "billing_topup_activated",
    "billing_topup_deactivated",
    "billing_topup_deleted",
    "billing_topup_checkout_created",
    "billing_topup_payment_settled",
    "billing_topup_granted",
    "billing_topup_expired",
    "billing_topup_cancelled",
    "billing_topup_platform_granted",
    "billing_topup_refund_reviewed",
    "billing_custom_plan_offered",
    "billing_custom_plan_offer_accepted",
    "billing_custom_plan_offer_declined",
    "billing_custom_plan_offer_activated",
    "billing_custom_plan_offer_cancelled",
    "billing_custom_plan_offer_expired",
    # 0081
    "billing_plan_price_created",
    "billing_plan_price_retired",
    # 0093
    "channel_connection_connected",
    "channel_connection_enabled",
    "channel_connection_disabled",
    "channel_connection_released",
    # 0095
    "channel_capacity_reduction_opened",
    "channel_capacity_reduction_resolved",
    "channel_capacity_selection_saved",
    "billing_topup_grant_withdrawn",
    # 0102
    "campaign_created",
    "campaign_audience_set",
    "campaign_paused",
    # 0107
    "campaign_header_media_uploaded",
    # 0109
    "campaign_settings_updated",
    "campaign_waiting",
    # 0115
    "campaign_updated",
    "campaign_duplicated",
    "campaign_deleted",
    "campaign_completed",
    "campaign_failed",
    "campaign_test_sent",
    "campaign_recipients_exported",
    # 0119
    "rate_card_uploaded",
    "rate_card_activated",
    # 0122
    "follow_up_settings_updated",
    "follow_up_stopped_by_person",
    # 0131
    "knowledge_document_replaced",
    "knowledge_document_metadata_updated",
    "knowledge_base_updated",
    "knowledge_base_deleted",
    # 0134
    "knowledge_settings_updated",
    # 0136
    "knowledge_embedding_switch",
    # 0140
    "contact_renamed",
    # 0142
    "member_role_changed",
)
AUDIT_ACTION_TYPE = _enum_type(
    AuditAction, name="audit_action", database_order=AUDIT_ACTION_DATABASE_ORDER
)


class AuditLog(Base, UUIDPrimaryKeyMixin):
    """One recorded act."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        # The workspace's own trail, newest first. Nullable tenant rows - the
        # platform's - are excluded by the index and read through the second.
        Index("ix_audit_logs_tenant_id_occurred_at", "tenant_id", "occurred_at"),
        Index("ix_audit_logs_occurred_at", "occurred_at"),
        Index("ix_audit_logs_action_occurred_at", "action", "occurred_at"),
        Index("ix_audit_logs_actor_id", "actor_id"),
        # One object's history, newest first, paged by (occurred_at, id):
        # a product's, a grant's (PLAT-G6). Built CONCURRENTLY by 0100.
        Index(
            "ix_audit_logs_target_type_target_id_occurred_at",
            "target_type",
            "target_id",
            "occurred_at",
            "id",
        ),
    )

    # Nullable: a platform administrator acts across workspaces rather than
    # inside one, and those acts are the ones most worth recording.
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="SET NULL"),
        nullable=True,
    )
    action: Mapped[AuditAction] = mapped_column(AUDIT_ACTION_TYPE, nullable=False)
    actor_kind: Mapped[AuditActorKind] = mapped_column(AUDIT_ACTOR_KIND_TYPE, nullable=False)
    # `SET NULL`, never `CASCADE`: deleting an account must not erase what that
    # account did. The label below is what keeps the row readable afterwards.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Copied at write time - an email, or "system". A join would produce a blank
    # column for exactly the deleted account somebody is asking about.
    actor_label: Mapped[str | None] = mapped_column(
        String(MAX_ACTOR_LABEL_LENGTH),
        nullable=True,
    )
    # What was acted on, as an opaque type and id plus a human label. Not a
    # foreign key: the target may be a row in any of a dozen tables, and half
    # the interesting entries describe something that has since been deleted.
    target_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    target_label: Mapped[str | None] = mapped_column(
        String(MAX_TARGET_LABEL_LENGTH),
        nullable=True,
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    # Whatever makes the entry explicable later: the plan somebody moved to, the
    # reason given for a void. Never a credential, and never a customer's words.
    meta: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB, nullable=True)

    def __repr__(self) -> str:  # pragma: no cover - diagnostic helper
        return f"AuditLog(action={self.action!r}, actor={self.actor_label!r})"


_CREATE_AUDIT_ACTION, _DROP_AUDIT_ACTION = ordered_type_ddl("audit_action")
event.listen(AuditLog.__table__, "before_create", _CREATE_AUDIT_ACTION)
event.listen(AuditLog.__table__, "after_drop", _DROP_AUDIT_ACTION)
