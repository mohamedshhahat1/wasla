import { PlanPage } from "../../../components/billing/plan-page";
import { titled } from "../../../lib/page-title";

export const generateMetadata = titled("app.nav.billing");

/** APP-BILL-01: the plan and subscription (the owner acts; an administrator reads - OQ-5). */
export default function BillingPage() {
  return <PlanPage />;
}
