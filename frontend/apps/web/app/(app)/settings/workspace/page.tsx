import { WorkspaceSettings } from "../../../../components/settings/workspace-settings";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.settings.workspaceTitle");

/** APP-SET-01: the workspace's own settings (owners and administrators). */
export default function WorkspaceSettingsPage() {
  return <WorkspaceSettings />;
}
