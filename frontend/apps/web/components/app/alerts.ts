"use client";

import { useQuery } from "@tanstack/react-query";

import { queryKey, unwrap } from "@wasla/api-client";

import { alertsOf, type Alert } from "../../lib/alerts";
import { useAgents } from "../ai/agents-list";
import { useSession } from "../session-provider";
import { useWorkspace } from "./workspace-context";

/** No live frame says a channel broke, so its health is asked for this often. */
export const HEALTH_EVERY_MS = 60_000;

/** What needs attention now, from the reads the other screens share. */
export function useAlerts(): Alert[] {
  const { session } = useSession();
  const { scope, role, decision, allowance } = useWorkspace();
  const connections = useQuery({
    queryKey: queryKey(scope, "channel-connections"),
    queryFn: () => unwrap(session.api.GET("/api/v1/channel-connections")),
    refetchInterval: HEALTH_EVERY_MS,
  });
  const agents = useAgents();
  return alertsOf({
    role,
    connections: connections.data,
    agents: agents.data,
    banners: decision.banners,
    allowance,
  });
}
