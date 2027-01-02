import { CloseWorkspace } from "../../../../../components/settings/close-workspace";
import { titled } from "../../../../../lib/page-title";

export const generateMetadata = titled("app.settings.closeTitle");

/** APP-SET-03: closing the workspace (the owner). */
export default function CloseWorkspacePage() {
  return <CloseWorkspace />;
}
