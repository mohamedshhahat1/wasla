import { ActivityLog } from "../../../../components/settings/activity-log";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.settings.activityTitle");

/** APP-SET-02: the workspace's activity (owners and administrators). */
export default function ActivityPage() {
  return <ActivityLog />;
}
