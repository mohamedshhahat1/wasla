import { EmbeddedSignupPage } from "../../../../../components/app/channels/embedded-signup";
import { titled } from "../../../../../lib/page-title";

export const generateMetadata = titled("app.embedded.title");

/** APP-CH-02b: Meta's Embedded Signup adapter (ADR-204, UA-03) - the one route with Meta's SDK. */
export default function ConnectWhatsAppEmbeddedPage() {
  return <EmbeddedSignupPage />;
}
