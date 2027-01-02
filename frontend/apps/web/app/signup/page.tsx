import { Suspense } from "react";

import { SignupForm } from "../../components/auth/signup-form";
import { PageGate } from "../../components/page-gate";
import { Shell } from "../../components/shell";
import { titled } from "../../lib/page-title";

export const generateMetadata = titled("auth.signup.title");

/** APP-AUTH-01 sign up (FE-2). */
export default function Page() {
  return (
    <Shell>
      <Suspense>
        <PageGate need="signed-out">
          <SignupForm />
        </PageGate>
      </Suspense>
    </Shell>
  );
}
