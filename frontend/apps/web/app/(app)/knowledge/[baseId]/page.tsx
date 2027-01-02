import { BaseDetail } from "../../../../components/knowledge/base-detail";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.nav.knowledge");

/** APP-KB-02: the id is the knowledge base's. */
export default async function KnowledgeBasePage({
  params,
}: {
  params: Promise<{ baseId: string }>;
}) {
  const { baseId } = await params;
  return <BaseDetail id={baseId} />;
}
