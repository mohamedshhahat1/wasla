import { InvoicesPage } from "../../../../components/billing/invoices";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.billing.invoices.title");

/** APP-BILL-04: the invoices (the owner's in the API). */
export default function BillingInvoicesPage() {
  return <InvoicesPage />;
}
