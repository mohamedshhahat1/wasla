import { PaymentMethodsPage } from "../../../../components/billing/payment-methods";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.billing.methods.title");

/** APP-BILL-03: the saved cards (the owner's). */
export default function BillingPaymentMethodsPage() {
  return <PaymentMethodsPage />;
}
