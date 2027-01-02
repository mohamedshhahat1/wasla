import { Suspense } from "react";

import { GoogleCallback } from "../../../../components/auth/google-callback";
import { Shell } from "../../../../components/shell";
import { titled } from "../../../../lib/page-title";

export const generateMetadata = titled("auth.google.title");

/** APP-AUTH-03 Google's return (FE-2). */
export default function Page() {
  return (
    <Shell>
      <Suspense>
        <GoogleCallback />
      </Suspense>
    </Shell>
  );
}
