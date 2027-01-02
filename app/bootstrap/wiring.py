"""Fills every port: the only file that knows both sides of one.

`install()` runs once at the start of each process that reaches a module with
ports - the API, the workers, the operator commands - and the test suite. A port
left empty stops the process there, rather than at the first request to need it.
"""

from __future__ import annotations

from app.bootstrap import deployment
from app.modules.agents import knowledge_access
from app.modules.agents import limits as agent_limits
from app.modules.agents import ports as agents
from app.modules.audit import ports as audit
from app.modules.billing import ports as billing
from app.modules.campaigns import reactions as campaign_reactions
from app.modules.campaigns.repositories.header_references import named_by_live_campaign
from app.modules.channels import limits as channel_limits
from app.modules.channels import ports as channels
from app.modules.channels.capacity import sweep as capacity_sweep
from app.modules.contacts import ports as contacts
from app.modules.conversations import lookups as conversation_lookups
from app.modules.conversations import ports as conversations
from app.modules.follow_ups import ports as follow_ups
from app.modules.follow_ups import reactions as follow_up_reactions
from app.modules.follow_ups.header_references import named_by_pending_follow_up
from app.modules.identity import lookups as identity_lookups
from app.modules.identity import ports as identity
from app.modules.leads import inbox_view
from app.modules.leads import ports as leads
from app.modules.media import limits as media_limits
from app.modules.media import ports as media
from app.modules.notifications import ports as notifications
from app.modules.rag import ports as rag
from app.modules.workspaces import ports as workspaces
from app.modules.workspaces.directory import MembershipDirectory
from app.shared.ports import Port, PortNotFilledError
from app.workflows.agent_turn.tools import build_default_registry
from app.workflows.inbound_messages import ports as inbound_messages
from app.workflows.inbound_messages.delivery_feedback import act_on_failed_status
from app.workflows.whatsapp_coexistence.coexistence import (
    apply_account_updates,
    store_coexistence_deliveries,
)
from app.workflows.workspace_lifecycle.member_departure import release_departing_member


def install() -> None:
    """Give every declared port its implementation, and refuse to go on without one."""
    audit.full_name_of.fill(identity_lookups.full_name_of)
    identity.workspace_directory.fill(MembershipDirectory)
    notifications.locale_of.fill(identity_lookups.locale_of)

    billing.agents_in_use.fill(agent_limits.agents_in_use)
    billing.ai_turns_held.fill(agent_limits.ai_turns_held)
    billing.release_expired_holds.fill(agent_limits.release_expired_holds)
    billing.storage_in_use.fill(media_limits.storage_in_use)
    billing.active_connections.fill(channel_limits.active_connections)
    billing.capacity_reductions.fill(deployment.capacity_reductions)
    billing.owner_notices.fill(deployment.owner_notices)
    billing.due_reductions.fill(capacity_sweep.due_reductions)
    billing.claim_reduction_notices.fill(capacity_sweep.claim_reduction_notices)
    billing.pause_campaigns.fill(campaign_reactions.pause_for_suspended_subscription)

    channels.release_limit_waits.fill(campaign_reactions.release_limit_waits)
    channels.cancel_waiting_follow_ups.fill(follow_up_reactions.cancel_for_connection)
    channels.paused_channels.fill(deployment.paused_channels)

    follow_ups.window_margin.fill(deployment.follow_up_window_margin)

    media.named_by_campaign.fill(named_by_live_campaign)
    media.named_by_follow_up.fill(named_by_pending_follow_up)
    media.connection_of.fill(conversation_lookups.connection_of)

    contacts.stop_reminders.fill(follow_up_reactions.stop_for_opt_out)
    contacts.credit_opt_out.fill(deployment.attribute_opt_out)
    contacts.conversations_of.fill(conversation_lookups.conversations_of)
    contacts.last_wrote.fill(conversation_lookups.last_wrote)

    conversations.taken_over.fill(follow_up_reactions.conversation_taken_over)
    conversations.assigned.fill(follow_up_reactions.conversation_assigned)
    conversations.closed.fill(follow_up_reactions.conversation_closed)
    conversations.replied.fill(follow_up_reactions.conversation_replied)
    conversations.customer_wrote.fill(deployment.attribute_reply)
    conversations.delivery_failed.fill(act_on_failed_status)
    conversations.open_lead.fill(inbox_view.open_lead)

    leads.lead_closed.fill(follow_up_reactions.lead_closed)

    agents.default_tools.fill(build_default_registry)
    rag.answering_agent_can_search.fill(knowledge_access.answering_agent_can_search)

    workspaces.release_quiet_campaigns.fill(campaign_reactions.release_quiet_waits)
    workspaces.release_quiet_follow_ups.fill(follow_up_reactions.release_follow_up_quiet_waits)
    workspaces.release_departing_member.fill(release_departing_member)

    inbound_messages.store_coexistence.fill(store_coexistence_deliveries)
    inbound_messages.apply_account_updates.fill(apply_account_updates)

    empty = [port.name for port in Port.declared if not port.is_filled]
    if empty:
        raise PortNotFilledError(f"No implementation for: {', '.join(sorted(empty))}.")


__all__ = ["install"]
