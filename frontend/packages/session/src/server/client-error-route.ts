/**
 * POST /client-errors (ARCH-17): one structured log line per browser error, read in the Worker's
 * logs. Same-origin JSON only, and only the fields `readReport` knows: the line holds no message,
 * no address, no person and no workspace.
 */
import { readReport } from "../client-error";
import { checkSessionRequest, readSessionBody } from "./session-route";

export function clientErrorRoute(options: {
  app: "web" | "console";
  appOrigin: () => string;
  log?: (line: string) => void;
}): (request: Request) => Promise<Response> {
  const log = options.log ?? ((line: string) => console.error(line));
  return async (request) => {
    const refused = checkSessionRequest(request, { appOrigin: options.appOrigin() });
    if (refused) return refused;
    const read = await readSessionBody(request);
    if ("refusal" in read) return read.refusal;
    const report = readReport(read.body);
    if (report) {
      log(JSON.stringify({ event: "frontend.client_error", app: options.app, ...report }));
    }
    return new Response(null, { status: 204, headers: { "Cache-Control": "no-store" } });
  };
}
