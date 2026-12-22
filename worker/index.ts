/**
 * weather-api Worker — minimal skeleton.
 * Serves the last good snapshot; auth is not implemented yet.
 */

interface Env {
  // TODO: add bindings (D1, KV) once the snapshot store is chosen.
}

const SOURCE = {
  source: "NOAA National Centers for Environmental Information (GHCN-Daily)",
  license: "PENDING-PRIMARY-QUOTE", // TODO: replace with the approved license string
  disclaimer: "Not affiliated with any government agency.",
};

function json(body: unknown, init: ResponseInit = {}): Response {
  const headers = new Headers(init.headers);
  // TODO: set from status/freshness.json once the ETL publishes it.
  headers.set("X-Data-Stale", "true");
  headers.set("Access-Control-Allow-Origin", "*"); // TODO: replace with CORS allowlist
  headers.set("Cache-Control", "public, max-age=3600");
  return new Response(JSON.stringify(body), { ...init, headers });
}

// TODO(auth): check for an API key header and rate-limit per key (100/hr free,
// auto-suspend at 10x limit — plan §12.5 #11). Keys live in Wrangler secrets, never in git.
// function authorize(request: Request, env: Env): Response | null {
//   const key = request.headers.get("x-api-key");
//   if (!key) return json({ error: "missing api key" }, { status: 401 });
//   return null;
// }

export default {
  async fetch(request: Request, _env: Env): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (pathname === "/health") return json({ ok: true, ...SOURCE });
    const match = pathname.match(/^\/v1\/stations\/([A-Za-z0-9]+)$/);
    if (match) {
      // Placeholder until the Worker reads the snapshot store.
      return json({ station_id: match[1], data: null, placeholder: true, ...SOURCE });
    }
    return json({ error: "not found" }, { status: 404 });
  },
} satisfies ExportedHandler<Env>;
