import { Home } from "../../components/app/home";
import { titled } from "../../lib/page-title";

export const generateMetadata = titled("app.nav.home");

/** "/" (APP-HOME, APP-WS-03): FE-2's routing first (AU-03), then home inside the shell. */
export default function HomePage() {
  return <Home />;
}
