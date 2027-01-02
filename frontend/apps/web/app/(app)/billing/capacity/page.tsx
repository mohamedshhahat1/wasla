import { CapacityPage } from "../../../../components/billing/usage-capacity";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.billing.capacity.title");

/** APP-BILL-06: channel capacity, top-ups and grants (the owner buys; an administrator reads). */
export default function BillingCapacityPage() {
  return <CapacityPage />;
}
