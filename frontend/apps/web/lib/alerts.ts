/**
 * What the bell says needs attention, beside the messages nobody has read: a channel that stopped
 * working, no AI agent answering, and the billing and plan states that stop something. Pure; each
 * alert lasts while its cause does, so nothing here is "seen" or put away.
 */
import { noAnsweringAgent, type AgentLike } from "./ai/agent-status";
import { canManageChannels } from "./channels";
import { allowanceExhausted, type AllowanceFacts, type GateBanner } from "./gates";
import { agentHref } from "./knowledge/view";
import type { TenantRole } from "./navigation";

/** The health answers that mean customers are not reached; `rate_limited` clears by itself. */
export const BROKEN_HEALTH = [
  "auth_failed",
  "permission_missing",
  "webhook_unhealthy",
  "provider_disconnected",
] as const;
export type BrokenHealth = (typeof BROKEN_HEALTH)[number];

export interface ConnectionFacts {
  id: string;
  status: string;
  health: string;
}

export type Alert =
  | { kind: "channel"; key: string; connectionId: string; health: BrokenHealth; href: string }
  | { kind: "no-agent"; key: "no-agent"; href: string | null }
  | {
      kind: "gate";
      key: "payment" | "billing-member" | "ended" | "capacity-over" | "capacity-reduction";
      href: string | null;
    }
  | { kind: "allowance"; key: "allowance"; href: string | null };

/**
 * A connection customers cannot use: an active one whose last answer from Meta was a refusal, or
 * one Meta itself disconnected (which also turns it off). One the workspace turned off or gave up
 * is its own decision, not a fault.
 */
export function brokenHealth(connection: ConnectionFacts): BrokenHealth | null {
  const health = BROKEN_HEALTH.find((value) => value === connection.health) ?? null;
  if (!health || connection.status === "released") return null;
  return connection.status === "active" || health === "provider_disconnected" ? health : null;
}

export function alertsOf(facts: {
  role: TenantRole | null;
  connections: readonly ConnectionFacts[] | undefined;
  agents: readonly AgentLike[] | undefined;
  banners: readonly GateBanner[];
  allowance: AllowanceFacts | null;
}): Alert[] {
  const manager = canManageChannels(facts.role);
  const alerts: Alert[] = [];
  for (const connection of facts.connections ?? []) {
    const health = brokenHealth(connection);
    if (!health) continue;
    alerts.push({
      kind: "channel",
      key: `channel:${connection.id}`,
      connectionId: connection.id,
      health,
      href: `/channels/${connection.id}`,
    });
  }
  for (const banner of facts.banners) {
    if (banner.key === "payment" || banner.key === "ended") {
      alerts.push({ kind: "gate", key: banner.key, href: "/billing" });
    } else if (banner.key === "billing-member") {
      alerts.push({ kind: "gate", key: banner.key, href: null });
    } else if (banner.key === "capacity") {
      const key = banner.detail === "over" ? "capacity-over" : "capacity-reduction";
      alerts.push({ kind: "gate", key, href: "/channels" });
    }
  }
  // Read from the allowance itself: its banner can be put away, and the replies stay paused.
  if (allowanceExhausted(facts.allowance)) {
    alerts.push({ kind: "allowance", key: "allowance", href: manager ? "/billing" : null });
  }
  const silent = facts.agents ? noAnsweringAgent(facts.agents) : null;
  if (silent) {
    const href = silent.kind === "defaultInactive" ? agentHref(silent.agentId) : "/ai/agents";
    alerts.push({ kind: "no-agent", key: "no-agent", href: manager ? href : null });
  }
  return alerts;
}
