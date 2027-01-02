/**
 * The activity log's words (AL-01 / AL-02, ADR-201). Every action a workspace's log can hold is said
 * in words; one this version does not know yet - a newer API's - is said as "made a change", never
 * as its code. Details are shown only for the fields named here.
 */

/** The actions the catalogue has words for (app.settings.activity.actions.*). */
export const WORDED_ACTIONS = [
  "member_invited",
  "invitation_revoked",
  "invitation_accepted",
  "member_removed",
  "member_left",
  "member_reinstated",
  "workspace_created",
  "workspace_updated",
  "workspace_ownership_transferred",
  "workspace_suspended",
  "workspace_restored",
  "workspace_deleted",
  "conversation_taken_over",
  "conversation_released_to_ai",
  "conversation_assigned",
  "conversation_reassigned",
  "conversation_unassigned",
  "conversation_closed",
  "conversation_reopened",
  "channel_connection_connected",
  "channel_connection_enabled",
  "channel_connection_disabled",
  "channel_connection_released",
  "agent_tool_granted",
  "agent_tool_revoked",
  "knowledge_base_created",
  "knowledge_base_updated",
  "knowledge_base_deleted",
  "knowledge_document_submitted",
  "knowledge_document_deleted",
  "knowledge_settings_updated",
  "campaign_created",
  "campaign_scheduled",
  "campaign_cancelled",
  "campaign_completed",
  "follow_up_settings_updated",
  "contact_renamed",
  "subscription_started",
  "subscription_plan_changed",
  "subscription_cancelled",
  "member_role_changed",
  "account_reauthenticated",
  "password_changed",
  "password_reset_completed",
  "refresh_token_reused",
  "email_verification_requested",
  "email_verified",
  "email_verification_failed",
  "login_succeeded",
  "login_failed",
  "google_login_succeeded",
  "google_login_failed",
  "google_identity_linked",
  "google_identity_link_failed",
  "google_identity_unlinked",
  "user_disabled",
  "user_enabled",
  "user_sessions_revoked",
  "user_deleted",
  "agent_handoff_requested",
  "agent_lead_recorded",
  "agent_follow_up_scheduled",
  "whatsapp_account_connected",
  "whatsapp_account_disabled",
  "whatsapp_account_enabled",
  "whatsapp_account_released",
  "whatsapp_account_verified",
  "subscription_resumed",
  "payment_recorded",
  "payment_refund_requested",
  "payment_refunded",
  "payment_refund_review_requested",
  "subscription_plan_withdrawn",
  "invoice_voided",
  "subscription_past_due",
  "subscription_suspended",
  "subscription_reactivated",
  "subscription_plan_change_scheduled",
  "subscription_scheduled_change_cancelled",
  "subscription_complimentary_grant",
  "billing_custom_plan_created",
  "billing_custom_plan_version_created",
  "billing_custom_plan_assigned",
  "billing_custom_plan_assignment_scheduled",
  "billing_custom_plan_offered",
  "billing_custom_plan_offer_accepted",
  "billing_custom_plan_offer_declined",
  "billing_custom_plan_offer_activated",
  "billing_custom_plan_offer_cancelled",
  "billing_custom_plan_offer_expired",
  "billing_topup_checkout_created",
  "billing_topup_payment_settled",
  "billing_topup_granted",
  "billing_topup_expired",
  "billing_topup_cancelled",
  "billing_topup_platform_granted",
  "billing_topup_refund_reviewed",
  "billing_topup_grant_withdrawn",
  "workspace_ownership_repaired",
  "campaign_audience_set",
  "campaign_paused",
  "campaign_header_media_uploaded",
  "campaign_settings_updated",
  "campaign_waiting",
  "campaign_updated",
  "campaign_duplicated",
  "campaign_deleted",
  "campaign_failed",
  "campaign_test_sent",
  "campaign_recipients_exported",
  "follow_up_stopped_by_person",
  "knowledge_document_reindex_requested",
  "knowledge_document_indexing_failed",
  "knowledge_document_replaced",
  "knowledge_document_metadata_updated",
  "media_downloaded",
  "media_sent",
  "channel_capacity_reduction_opened",
  "channel_capacity_reduction_resolved",
  "channel_capacity_selection_saved",
] as const;

/**
 * Platform actions the API never files under a workspace, so no workspace's log can hold them.
 * With the list above they are every action there is: a test holds the two to the API's own.
 */
export const PLATFORM_ACTIONS = [
  "platform_role_granted",
  "platform_role_revoked",
  "platform_overview_read",
  "platform_workspaces_read",
  "platform_audit_log_read",
  "platform_billing_read",
  "billing_plan_created",
  "billing_plan_updated",
  "billing_plan_version_created",
  "billing_plan_activated",
  "billing_plan_deactivated",
  "billing_plan_deleted",
  "billing_plan_migration_scheduled",
  "billing_plan_price_created",
  "billing_plan_price_retired",
  "billing_reconciliation_started",
  "billing_reconciliation_resolved",
  "billing_incident_resolved",
  "billing_topup_created",
  "billing_topup_updated",
  "billing_topup_activated",
  "billing_topup_deactivated",
  "billing_topup_deleted",
  "rate_card_uploaded",
  "rate_card_activated",
  "knowledge_embedding_switch",
  "workspace_purged",
] as const;

const WORDED: ReadonlySet<string> = new Set(WORDED_ACTIONS);

export function hasWords(action: string): boolean {
  return WORDED.has(action);
}

/** The sentence of an action under `app.settings`; an action not known here is "made a change". */
export function actionKey(action: string): "activity.actions.member_invited" {
  return (
    hasWords(action) ? `activity.actions.${action}` : "activity.otherAction"
  ) as "activity.actions.member_invited";
}

/** The before / after fields the screen knows how to say (AL-02); anything else is not shown. */
export const SHOWN_CHANGES = ["role", "name", "slug", "timezone"] as const;

export function changesOf(
  metadata: Record<string, unknown> | null | undefined,
): Array<{ field: (typeof SHOWN_CHANGES)[number]; from: string | null; to: string }> {
  if (!metadata) return [];
  const out: Array<{ field: (typeof SHOWN_CHANGES)[number]; from: string | null; to: string }> = [];
  for (const field of SHOWN_CHANGES) {
    const to = metadata[field];
    if (typeof to !== "string") continue;
    const previous = metadata[`previous_${field}`];
    out.push({ field, from: typeof previous === "string" ? previous : null, to });
  }
  return out;
}

/** What an entry names as its object: free text, or a code the catalogue has a word for. */
export type Target =
  { kind: "text"; text: string } | { kind: "tool" | "plan" | "channel"; code: string };

const CODED: Readonly<Record<string, "tool" | "plan" | "channel">> = {
  agent_tool: "tool",
  plan: "plan",
  subscription: "plan",
  custom_plan_offer: "plan",
  channel_connection: "channel",
};

/** Objects the log names by an internal code alone: the sentence says enough without it. */
const UNNAMED: ReadonlySet<string> = new Set([
  "workspace",
  "tenant",
  "plan_price",
  "topup_product",
  "topup_purchase",
  "channel_capacity_reduction",
  "billing_incident",
]);

export function targetOf(entry: {
  target_type?: string | null;
  target_label?: string | null;
}): Target | null {
  const { target_type: type, target_label: label } = entry;
  if (!label || (type && UNNAMED.has(type))) return null;
  const kind = type ? CODED[type] : undefined;
  return kind ? { kind, code: label } : { kind: "text", text: label };
}

/**
 * The next page's bound. The API pages by `until` (exclusive), newest first, and what one act wrote
 * carries one moment: asked to end at the last row's own, the next page would leave out the rest of
 * that act. So it ends a millisecond later, and what comes twice is shown once (`mergePages`). When
 * a whole page is one moment there is nothing later to ask for, and the moment itself is passed.
 */
export function nextUntil(
  rows: ReadonlyArray<{ occurred_at: string }>,
  asked: string | null = null,
): string | null {
  const last = rows.at(-1)?.occurred_at;
  if (last === undefined) return null;
  const later = new Date(Date.parse(last) + 1).toISOString();
  return later === asked ? last : later;
}

export function mergePages<T extends { id: string }>(pages: ReadonlyArray<readonly T[]>): T[] {
  const seen = new Set<string>();
  const out: T[] = [];
  for (const page of pages) {
    for (const row of page) {
      if (seen.has(row.id)) continue;
      seen.add(row.id);
      out.push(row);
    }
  }
  return out;
}
