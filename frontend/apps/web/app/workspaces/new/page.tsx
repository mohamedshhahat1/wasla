import { Suspense } from "react";

import { PageGate } from "../../../components/page-gate";
import { Shell } from "../../../components/shell";
import { CreateWorkspaceForm } from "../../../components/workspace/workspaces";
import { titled } from "../../../lib/page-title";

export const generateMetadata = titled("auth.workspace.createTitle");

/** APP-WS-01 create a workspace (FE-2). */
export default function Page() {
  return (
    <Shell>
      <Suspense>
        <PageGate need="verified">
          <CreateWorkspaceForm />
        </PageGate>
      </Suspense>
    </Shell>
  );
}
