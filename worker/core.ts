/**
 * claritysources weather API: request handling core.
 *
 * Portable by design (plan 3.4): only the standard Fetch API (Request / Response /
 * Headers / URL) is used, so this file runs unchanged on Cloudflare Workers, Deno
 * Deploy, Vercel Edge or plain Node (the tests run it under `node --test`).
 * `index.ts` is the thin Workers entry point.
 *
 * STATUS: pre-launch skeleton. No dataset is published yet, so station routes answer
 * 503 `dataset_not_published`. API keys and rate limiting land together with the data
 * path and need a P-lane review first (plan 6.2, 12.5 #11).
 * The only write routes are the feature-flagged waitlist endpoints in waitlist.ts.
 */

import { handleWaitlist, isWaitlistPath, waitlistEnabled, type WaitlistEnv } from "./waitlist.ts";

export const SERVICE = "claritysources-weather-api";
export const VERSION = "0.1.0";
export const DOCS_URL = "https://claritysources.com/docs/";

export const SOURCE = {
  name: "NOAA National Centers for Environmental Information (NCEI), GHCN-Daily",
  url: "https://www.ncei.noaa.gov/products/land-based-station/global-historical-climatology-network-daily",
};
export const DISCLAIMER = "Not affiliated with any government agency.";

/** Dataset state. Replaced by status/freshness.json from the ETL once a snapshot is published. */
export const DATASET = {
  id: "noaa-ghcn-daily",
  state: "pre-launch",
  published: false,
  stations: 0,
  last_updated: null as string | null,
};

/** GHCN station IDs are 11 characters (e.g. USW00094728); source.yaml allows 6 to 11 [A-Z0-9]. */
const STATION_ID = /^[A-Za-z0-9]{6,11}$/;

type Json = Record<string, unknown>;

function headers(extra: Record<string, string> = {}): Headers {
  const h = new Headers({
    "content-type": "application/json; charset=utf-8",
    "x-content-type-options": "nosniff",
    "x-robots-tag": "noindex, nofollow",
    "referrer-policy": "no-referrer",
    "access-control-allow-origin": "*", // read-only public data, no cookies/credentials
    "access-control-allow-methods": "GET, HEAD, OPTIONS",
    "access-control-allow-headers": "x-api-key, content-type",
    "access-control-max-age": "86400",
    "cache-control": "no-store",
  });
  for (const [k, v] of Object.entries(extra)) h.set(k, v);
  return h;
}

function json(body: Json, status = 200, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: headers(extra) });
}

function error(status: number, code: string, message: string, extra: Record<string, string> = {}): Response {
  return json({ error: code, message, docs: DOCS_URL }, status, extra);
}

/** Headers every /v1 data response carries while no fresh snapshot exists (plan 3.3). */
const STALE = { "x-data-stale": "true" };

function route(pathname: string): Response {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;

  if (path === "/") {
    return json(
      {
        service: SERVICE,
        version: VERSION,
        status: DATASET.state,
        docs: DOCS_URL,
        endpoints: ["/health", "/v1/status", "/v1/stations/{station_id}"],
        source: SOURCE,
        disclaimer: DISCLAIMER,
      },
      200,
      { "cache-control": "public, max-age=300" },
    );
  }

  if (path === "/health") {
    return json({ ok: true, service: SERVICE, version: VERSION, dataset: DATASET.state, time: new Date().toISOString() });
  }

  if (path === "/v1/status") {
    return json({ dataset: DATASET, source: SOURCE, disclaimer: DISCLAIMER }, 200, {
      ...STALE,
      "cache-control": "public, max-age=60",
    });
  }

  const station = path.match(/^\/v1\/stations\/([^/]+)$/);
  if (station) {
    if (!STATION_ID.test(station[1])) {
      return error(400, "invalid_station_id", "Station IDs are 6 to 11 letters/digits, e.g. USW00094728.", STALE);
    }
    return error(
      503,
      "dataset_not_published",
      "The dataset is not published yet. Only /health and /v1/status are live during pre-launch.",
      { ...STALE, "retry-after": "86400" },
    );
  }

  return error(404, "not_found", "Unknown path.");
}

export function handle(request: Request, env: WaitlistEnv = {}): Response | Promise<Response> {
  const method = request.method.toUpperCase();
  if (isWaitlistPath(new URL(request.url).pathname)) {
    // The only write routes (waitlist.ts). They answer 404 like any unknown path until WAITLIST_ENABLED is "true".
    return waitlistEnabled(env) ? handleWaitlist(request, env) : error(404, "not_found", "Unknown path.");
  }
  if (method === "OPTIONS") return new Response(null, { status: 204, headers: headers() });
  if (method !== "GET" && method !== "HEAD") {
    return error(405, "method_not_allowed", "This API is read-only: use GET.", { allow: "GET, HEAD, OPTIONS" });
  }
  const res = route(new URL(request.url).pathname);
  return method === "HEAD" ? new Response(null, { status: res.status, headers: res.headers }) : res;
}
