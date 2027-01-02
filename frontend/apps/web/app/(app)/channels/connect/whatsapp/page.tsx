import { ConnectAdapterPage } from "../../../../../components/app/channels/connect-adapter";
import { titled } from "../../../../../lib/page-title";

export const generateMetadata = titled("app.connect.title");

/** APP-CH-02: the assisted WhatsApp adapter (CN-02). */
export default function ConnectWhatsAppPage() {
  return <ConnectAdapterPage adapterKey="whatsapp" />;
}
