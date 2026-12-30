import { clientErrorRoute } from "@wasla/session/server";

/** POST /client-errors (ARCH-17): a browser error, as one line in the Worker's logs. */
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export const POST = clientErrorRoute({
  app: "console",
  appOrigin: () => process.env["PUBLIC_CONSOLE_ORIGIN"] ?? "",
});
