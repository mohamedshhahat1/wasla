import { UsagePage } from "../../../../components/billing/usage-capacity";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.billing.usage.title");

/** APP-BILL-05: usage and the AI allowance (owners and administrators). */
export default function BillingUsagePage() {
  return <UsagePage />;
}
