import { InvitationsPage } from "../../../../components/team/invitations-page";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("app.team.invitationsTitle");

/** APP-TEAM-02: invitations (owners and administrators). */
export default function TeamInvitationsPage() {
  return <InvitationsPage />;
}
