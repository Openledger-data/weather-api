/**
 * Waitlist endpoints: POST /waitlist (join), POST /waitlist/delete. Every other method answers 405:
 * there is no public count route, because a count anyone can read shows when an address was added.
 *
 * Plan references: M0 "waitlist page (email capture to D1)", 12.5 #4 (privacy on email capture),
 * M2 "convert waitlist signups to keys". Portable like core.ts: standard Fetch API only. All storage
 * goes through WaitlistStore, backed by D1 in production and by in-memory SQLite in the tests.
 *
 * Privacy posture: a row is email, status, created_at and source. Never IP, user agent or referrer.
 * source is a server-side constant (WAITLIST_SOURCE); whatever the client sends is ignored.
 * The routes are OFF (404) unless the Worker has WAITLIST_ENABLED = "true" and the WAITLIST_DB binding.
 *
 * Retention: rows are deleted 24 months after sign-up, on every valid sign-up attempt (refused or not).
 * There is no scheduled prune yet, so a list with no sign-up attempts keeps old rows until the next one.
 *
 * STATUS: rows are stored "pending". Double opt-in mail does not exist yet (the domain publishes
 * "v=spf1 -all"), so sign-ups from Europe are refused with 451 until it does (plan 12.5 #4).
 */

export const WAITLIST_PATH = "/waitlist";
export const WAITLIST_DELETE_PATH = "/waitlist/delete";
export const WAITLIST_PAGE = "https://claritysources.com/waitlist/";
export const PRIVACY_PAGE = "https://claritysources.com/privacy/";

/** Retention and abuse caps. The caps are soft: two concurrent requests can both pass the check. */
export const RETENTION_MONTHS = 24;
export const MAX_PER_HOUR = 200;
export const MAX_ROWS = 10_000;

const MAX_BODY_BYTES = 4096;
const SITE_ORIGINS = ["https://claritysources.com", "https://www.claritysources.com"];
/** Form field that stays empty for humans; bots that fill every field reveal themselves.
 * The name is deliberately meaningless: browsers autofill fields called "website", "url" or "name",
 * which would silently drop a real sign-up. The site form must use the same name. */
const HONEYPOT_FIELD = "cs_blank";
/** Label stored in the source column. Never taken from the request. */
export const WAITLIST_SOURCE = "waitlist-page";

export type D1Stmt = { bind(...values: unknown[]): D1Stmt; first<T = unknown>(column: string): Promise<T | null>; run(): Promise<unknown> };
export type D1Like = { prepare(sql: string): D1Stmt };
export type WaitlistRow = { email: string; status: string; createdAt: string; source: string | null };
export type WaitlistStore = {
  /** Resolves true when a new row was written, false when the address was already listed. */
  insert(row: WaitlistRow): Promise<boolean>;
  count(): Promise<number>;
  countSince(iso: string): Promise<number>;
  remove(normalizedEmail: string): Promise<boolean>;
  pruneBefore(iso: string): Promise<number>;
};
export type WaitlistEnv = { WAITLIST_ENABLED?: unknown; WAITLIST_DB?: unknown };

export function waitlistEnabled(env: WaitlistEnv | undefined): boolean {
  return !!env && env.WAITLIST_ENABLED === "true" && !!env.WAITLIST_DB;
}

export function isWaitlistPath(pathname: string): boolean {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  return path === WAITLIST_PATH || path === WAITLIST_DELETE_PATH;
}

// ---------------------------------------------------------------- storage

/** D1 adapter. The only place that knows SQL; waitlist.sql holds the schema the statements expect. */
export function d1WaitlistStore(db: D1Like): WaitlistStore {
  const changes = (r: unknown) => Number((r as { meta?: { changes?: unknown } } | null)?.meta?.changes ?? 0);
  const count = (sql: string, ...params: unknown[]) =>
    db.prepare(sql).bind(...params).first<number>("n").then((n) => n ?? 0) as Promise<number>;
  return {
    insert: (row) =>
      db
        .prepare("INSERT INTO waitlist (email, status, created_at, source) VALUES (?, ?, ?, ?) ON CONFLICT(email) DO NOTHING")
        .bind(row.email, row.status, row.createdAt, row.source)
        .run()
        .then(changes)
        .then((n) => n > 0),
    count: () => count("SELECT COUNT(*) AS n FROM waitlist"),
    countSince: (iso) => count("SELECT COUNT(*) AS n FROM waitlist WHERE created_at >= ?", iso),
    remove: (email) =>
      db.prepare("DELETE FROM waitlist WHERE email = ?").bind(email).run().then(changes).then((n) => n > 0),
    pruneBefore: (iso) => db.prepare("DELETE FROM waitlist WHERE created_at < ?").bind(iso).run().then(changes),
  };
}

// ---------------------------------------------------------------- input

/** Lowercases, trims and syntax-checks. Returns null for anything that is not one plain address. */
export function normalizeEmail(raw: string): string | null {
  if (typeof raw !== "string") return null;
  const email = raw.trim().toLowerCase();
  if (email.length < 6 || email.length > 254) return null;
  const at = email.lastIndexOf("@");
  if (at <= 0 || at !== email.indexOf("@")) return null;
  const local = email.slice(0, at);
  const domain = email.slice(at + 1);
  if (local.length > 64 || local.startsWith(".") || local.endsWith(".") || local.includes("..")) return null;
  if (!/^[a-z0-9!#$%&'*+/=?^_`{|}~.-]+$/.test(local)) return null;
  if (!/^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/.test(domain)) return null;
  if (!/\.[a-z]{2,}$/.test(domain)) return null;
  return email;
}

function continent(request: Request): string | undefined {
  const cf = (request as { cf?: { continent?: unknown } }).cf;
  return typeof cf?.continent === "string" ? cf.continent : undefined;
}

async function readBounded(stream: ReadableStream<Uint8Array> | null): Promise<string | null> {
  if (!stream) return "";
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > MAX_BODY_BYTES) {
        await reader.cancel();
        return null;
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(out);
}

/** Only a real HTML form post is redirected back to the site. Everything else gets JSON with its status code. */
function isFormPost(request: Request): boolean {
  const type = (request.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
  return (
    request.method.toUpperCase() === "POST" &&
    type === "application/x-www-form-urlencoded" &&
    !(request.headers.get("accept") ?? "").includes("application/json")
  );
}

type Body = { fields: URLSearchParams } | { error: "too_large" | "unsupported_media_type" };

/** Reads urlencoded or JSON bodies into flat string fields. Anything else is reported, never guessed. */
async function readFields(request: Request): Promise<Body> {
  const text = await readBounded(request.body);
  if (text === null) return { error: "too_large" };
  const type = (request.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
  if (type === "application/json") {
    try {
      const data = JSON.parse(text) as unknown;
      const flat = Object.entries(data && typeof data === "object" ? (data as Record<string, unknown>) : {})
        .filter((pair): pair is [string, string] => typeof pair[1] === "string");
      return { fields: new URLSearchParams(flat) };
    } catch {
      return { fields: new URLSearchParams() };
    }
  }
  if (type === "application/x-www-form-urlencoded" || type === "" || type === "text/plain") {
    return { fields: new URLSearchParams(text) };
  }
  return { error: "unsupported_media_type" };
}

// ---------------------------------------------------------------- responses

type Outcome =
  | { kind: "added"; status: 201 }
  | { kind: "removed"; status: 200 }
  | { kind: "method_not_allowed"; status: 405 }
  | { kind: "forbidden_origin"; status: 403 }
  | { kind: "region_not_open"; status: 451 }
  | { kind: "invalid_email"; status: 400 }
  | { kind: "too_large"; status: 413 }
  | { kind: "unsupported_media_type"; status: 415 }
  | { kind: "rate_limited"; status: 429 }
  | { kind: "waitlist_full"; status: 503 }
  | { kind: "store_error"; status: 503 };

const OUTCOME = {
  added: { kind: "added", status: 201 },
  removed: { kind: "removed", status: 200 },
  method_not_allowed: { kind: "method_not_allowed", status: 405 },
  forbidden_origin: { kind: "forbidden_origin", status: 403 },
  region_not_open: { kind: "region_not_open", status: 451 },
  invalid_email: { kind: "invalid_email", status: 400 },
  too_large: { kind: "too_large", status: 413 },
  unsupported_media_type: { kind: "unsupported_media_type", status: 415 },
  rate_limited: { kind: "rate_limited", status: 429 },
  waitlist_full: { kind: "waitlist_full", status: 503 },
  store_error: { kind: "store_error", status: 503 },
} as const satisfies Record<string, Outcome>;

const MESSAGE: Record<Outcome["kind"], string> = {
  added: "You are on the waitlist.",
  removed: "If that address was on the waitlist, it has been removed.",
  method_not_allowed: "Use POST for /waitlist and /waitlist/delete.",
  forbidden_origin: "Sign-ups are accepted only from the Clarity Sources website.",
  region_not_open: "Sign-ups are not open in your region yet.",
  invalid_email: "Enter one email address.",
  too_large: "The request body is too large.",
  unsupported_media_type: "Send application/x-www-form-urlencoded or application/json.",
  rate_limited: "Too many sign-ups right now. Try again later.",
  waitlist_full: "The waitlist is full.",
  store_error: "The waitlist could not be written. Try again later.",
};

function baseHeaders(): Record<string, string> {
  return {
    "content-type": "application/json; charset=utf-8",
    "x-content-type-options": "nosniff",
    "x-robots-tag": "noindex, nofollow",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
  };
}

/** The waitlist routes answer only the site origin. Every other origin gets no CORS headers at all. */
function cors(request: Request): Record<string, string> {
  const origin = request.headers.get("origin");
  return origin && SITE_ORIGINS.includes(origin)
    ? { "access-control-allow-origin": origin, vary: "origin" }
    : { vary: "origin" };
}

function reply(request: Request, outcome: Outcome, page: string, extra: Record<string, string> = {}): Response {
  const headers: Record<string, string> = { ...baseHeaders(), ...cors(request), ...extra };
  if (outcome.kind === "rate_limited") headers["retry-after"] = "3600";
  if (outcome.kind === "method_not_allowed") headers.allow = "POST, OPTIONS";
  if (!isFormPost(request)) {
    const ok = outcome.status < 400;
    const body = ok
      ? { ok: true, result: outcome.kind }
      : { ok: false, error: outcome.kind, message: MESSAGE[outcome.kind], docs: PRIVACY_PAGE };
    return new Response(JSON.stringify(body), { status: outcome.status, headers });
  }
  const target = new URL(page);
  target.searchParams.set("r", outcome.kind);
  return new Response(null, { status: 303, headers: { ...headers, location: target.toString() } });
}

// ---------------------------------------------------------------- handlers

/** Origin, region and body checks shared by both POST routes. Resolves fields, or the refusal to return. */
async function guard(request: Request, page: string, regionsClosed = true): Promise<Response | URLSearchParams> {
  if (!SITE_ORIGINS.includes(request.headers.get("origin") ?? "")) return reply(request, OUTCOME.forbidden_origin, page);
  // Removal is a data-subject right, so only the sign-up route closes regions.
  if (regionsClosed && continent(request) === "EU") return reply(request, OUTCOME.region_not_open, page);
  const body = await readFields(request);
  if ("error" in body) {
    return reply(request, body.error === "too_large" ? OUTCOME.too_large : OUTCOME.unsupported_media_type, page);
  }
  return body.fields;
}

export async function join(request: Request, store: WaitlistStore, now: Date = new Date()): Promise<Response> {
  const guarded = await guard(request, WAITLIST_PAGE);
  if (guarded instanceof Response) return guarded;
  const email = normalizeEmail(guarded.get("email") ?? "");
  if (!email) return reply(request, OUTCOME.invalid_email, WAITLIST_PAGE);
  // Honeypot: answer like a success and store nothing, so the bot learns nothing.
  if (guarded.get(HONEYPOT_FIELD)) return reply(request, OUTCOME.added, WAITLIST_PAGE);

  // Retention runs on every valid sign-up attempt, BEFORE the caps: a list full of expired rows clears
  // itself instead of refusing everyone. There is no scheduled prune yet (follow-up).
  const cutoff = new Date(now);
  cutoff.setUTCMonth(cutoff.getUTCMonth() - RETENTION_MONTHS);
  await store.pruneBefore(cutoff.toISOString());

  const hourAgo = new Date(now.getTime() - 3_600_000).toISOString();
  if ((await store.countSince(hourAgo)) >= MAX_PER_HOUR) return reply(request, OUTCOME.rate_limited, WAITLIST_PAGE);
  if ((await store.count()) >= MAX_ROWS) return reply(request, OUTCOME.waitlist_full, WAITLIST_PAGE);

  await store.insert({ email, status: "pending", createdAt: now.toISOString(), source: WAITLIST_SOURCE });
  // A repeat sign-up gets the same reply as a new one: nothing here reveals whether an address is listed.
  return reply(request, OUTCOME.added, WAITLIST_PAGE);
}

export async function remove(request: Request, store: WaitlistStore): Promise<Response> {
  const guarded = await guard(request, PRIVACY_PAGE, false);
  if (guarded instanceof Response) return guarded;
  const email = normalizeEmail(guarded.get("email") ?? "");
  if (email) await store.remove(email);
  return reply(request, OUTCOME.removed, PRIVACY_PAGE);
}

export async function handleWaitlist(request: Request, env: WaitlistEnv): Promise<Response> {
  const method = request.method.toUpperCase();
  const pathname = new URL(request.url).pathname;
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  const allowed = "POST, OPTIONS";

  if (method === "OPTIONS") {
    return new Response(null, {
      status: 204,
      headers: {
        ...baseHeaders(),
        ...cors(request),
        "access-control-allow-methods": allowed,
        "access-control-allow-headers": "content-type",
        "access-control-max-age": "86400",
      },
    });
  }

  const store = d1WaitlistStore(env.WAITLIST_DB as D1Like);
  try {
    let res: Response;
    if (method === "POST") {
      res = path === WAITLIST_PATH ? await join(request, store) : await remove(request, store);
    } else {
      // GET and HEAD land here too: there is no count route. HEAD gets the same status and headers, no body.
      res = reply(request, OUTCOME.method_not_allowed, WAITLIST_PAGE);
      if (method === "HEAD") res = new Response(null, { status: res.status, headers: res.headers });
    }
    return res;
  } catch {
    // Never leak storage details to the client. Invocation logs are off (wrangler.toml) and this code
    // prints nothing, so nothing from the request reaches Workers Logs.
    return reply(request, OUTCOME.store_error, path === WAITLIST_PATH ? WAITLIST_PAGE : PRIVACY_PAGE);
  }
}
