import { LeadsList } from "../../../components/customers/leads-list";
import { titled } from "../../../lib/page-title";

export const generateMetadata = titled("app.nav.leads");

/** APP-CUS-02. */
export default function LeadsPage() {
  return <LeadsList />;
}
