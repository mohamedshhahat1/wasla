import { AgentDetail } from "../../../../../components/ai/agent-detail";
import { titled } from "../../../../../lib/page-title";

export const generateMetadata = titled("app.nav.ai");

/** APP-AI-01: the id is the agent's. */
export default async function AgentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <AgentDetail id={id} />;
}
