import { KnowledgeHome } from "../../../components/knowledge/knowledge-home";
import { titled } from "../../../lib/page-title";

export const generateMetadata = titled("app.nav.knowledge");

/** APP-KB-01: the knowledge bases, the answer settings, a test question and the gaps. */
export default function KnowledgePage() {
  return <KnowledgeHome />;
}
