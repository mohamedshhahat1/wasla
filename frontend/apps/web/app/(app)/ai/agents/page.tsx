import { AgentsList } from "../../../../components/ai/agents-list";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.nav.ai");

/** APP-AI-01: the agents of the workspace (every member reads; owners and administrators write). */
export default function AgentsPage() {
  return <AgentsList />;
}
