import { ContactsList } from "../../../components/customers/contacts-list";
import { titled } from "../../../lib/page-title";

export const generateMetadata = titled("app.nav.contacts");

/** APP-CUS-01, the list. */
export default function ContactsPage() {
  return <ContactsList />;
}
