import { ChannelsList } from "../../../components/app/channels/channels-list";
import { titled } from "../../../lib/page-title";

export const generateMetadata = titled("app.nav.channels");

/** APP-CH-01. */
export default function ChannelsPage() {
  return <ChannelsList />;
}
