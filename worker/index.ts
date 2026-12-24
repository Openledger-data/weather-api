/**
 * Cloudflare Workers entry point. All request logic lives in core.ts so it stays portable
 * (plan 3.4). No secrets here: use `wrangler secret put` for anything sensitive.
 *
 * `env` carries the bindings declared in wrangler.toml. Today that is WAITLIST_ENABLED and the
 * WAITLIST_DB D1 binding; without both, the waitlist routes answer 404.
 */
import { handle } from "./core.ts";
import type { WaitlistEnv } from "./waitlist.ts";

export default {
  fetch(request: Request, env: WaitlistEnv = {}): Response | Promise<Response> {
    return handle(request, env);
  },
};
