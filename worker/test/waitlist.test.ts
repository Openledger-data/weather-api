// Contract tests for the waitlist routes. Run: node --test worker/test/waitlist.test.ts (Node >= 22.18).
// The SQL in waitlist.ts is executed against real SQLite (node:sqlite) through a D1-shaped adapter,
// so the statements are exercised, not mocked. No network, no Cloudflare account.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync, type StatementSync } from "node:sqlite";
import { handle } from "../core.ts";
import worker from "../index.ts";
import { d1WaitlistStore, normalizeEmail, MAX_PER_HOUR, MAX_ROWS } from "../waitlist.ts";

const API = "https://api.claritysources.com";
const SITE = "https://claritysources.com";
const SCHEMA = readFileSync(new URL("../waitlist.sql", import.meta.url), "utf8");
const NOW = new Date("2026-12-23T05:00:00.000Z");

/** D1-shaped adapter over node:sqlite: same prepare/bind/first/run surface the Worker code uses. */
function sqliteDb() {
  const db = new DatabaseSync(":memory:");
  db.exec(SCHEMA);
  // node:sqlite has no bind(): values are carried here and passed to get()/run().
  const wrap = (stmt: StatementSync, bound: never[] = []) => ({
    bind(...values: unknown[]) {
      return wrap(stmt, values as never[]);
    },
    async first(column?: string) {
      const row = stmt.get(...bound) as Record<string, unknown> | undefined;
      return row ? (column ? row[column] : row) : null;
    },
    async run() {
      const info = stmt.run(...bound);
      return { success: true, results: [], meta: { changes: Number(info.changes) } };
    },
  });
  return { prepare: (sql: string) => wrap(db.prepare(sql)), raw: db };
}

function setup() {
  const db = sqliteDb();
  const env = { WAITLIST_ENABLED: "true", WAITLIST_DB: db };
  const store = d1WaitlistStore(db);
  const call = (path: string, init: RequestInit) => handle(new Request(API + path, init), env) as Promise<Response>;
  // urlencoded posts that ask for JSON, so they report status codes; redirect tests opt into text/html.
  const form = { origin: SITE, "content-type": "application/x-www-form-urlencoded", accept: "application/json" };
  const post = (path: string, fields: Record<string, string>, headers: Record<string, string> = {}) =>
    call(path, { method: "POST", headers: { ...form, ...headers }, body: new URLSearchParams(fields).toString() });
  const json = (path: string, body: unknown, headers: Record<string, string> = {}) =>
    call(path, { method: "POST", headers: { origin: SITE, "content-type": "application/json", accept: "application/json", ...headers }, body: JSON.stringify(body) });
  const rows = () => db.raw.prepare("SELECT email, status, created_at, source FROM waitlist ORDER BY email").all();
  const seed = (n: number, iso: string) => {
    db.raw.exec("BEGIN");
    const ins = db.raw.prepare("INSERT INTO waitlist (email, status, created_at) VALUES (?, 'pending', ?)");
    for (let i = 0; i < n; i++) ins.run("seed" + i + "@example.com", iso);
    db.raw.exec("END");
  };
  return { db, env, store, call, post, json, rows, seed };
}

test("flag off: the routes do not exist", async () => {
  for (const env of [{}, { WAITLIST_ENABLED: "false", WAITLIST_DB: {} }, { WAITLIST_ENABLED: "true" }, { WAITLIST_ENABLED: true, WAITLIST_DB: {} }]) {
    for (const init of [{ method: "POST", headers: { origin: SITE }, body: "email=a@b.co" }, { method: "GET" }]) {
      const res = (await handle(new Request(API + "/waitlist", init), env)) as Response;
      assert.equal(res.status, 404);
      assert.deepEqual(await res.json(), { error: "not_found", message: "Unknown path.", docs: "https://claritysources.com/docs/" });
    }
  }
});

test("JSON sign-up stores one pending row and answers 201", async () => {
  const t = setup();
  const res = await t.post("/waitlist", { email: "  Person@Example.COM ", source: "Docs Page" });
  assert.equal(res.status, 201);
  assert.deepEqual(await res.json(), { ok: true, result: "added" });
  const row = t.rows()[0];
  assert.equal(row.email, "person@example.com");
  assert.equal(row.status, "pending");
  assert.equal(row.source, "waitlist-page");
  assert.ok(!Number.isNaN(Date.parse(row.created_at)));
});

test("JSON bodies work the same way", async () => {
  const t = setup();
  assert.equal((await t.json("/waitlist", { email: "json@example.com", source: "api" })).status, 201);
  assert.deepEqual(t.rows().map((r) => r.email), ["json@example.com"]);
  assert.equal(t.rows()[0].source, "waitlist-page");
});

test("the source label is a server-side constant, whatever the client sends", async () => {
  const t = setup();
  for (const source of ["Docs Page", "<script>", "x".repeat(3000), "", "https://evil.example/"]) {
    const res = await t.post("/waitlist", { email: `s${t.rows().length}@example.com`, source });
    assert.equal(res.status, 201, JSON.stringify(source).slice(0, 40));
  }
  assert.deepEqual([...new Set(t.rows().map((r) => r.source))], ["waitlist-page"]);
});

test("form sign-up redirects back to the page with ?r=added", async () => {
  const t = setup();
  const res = await t.post("/waitlist", { email: "form@example.com" }, { accept: "text/html" });
  assert.equal(res.status, 303);
  assert.equal(res.headers.get("location"), "https://claritysources.com/waitlist/?r=added");
  assert.equal(t.rows().length, 1);
});

test("trailing slashes are tolerated on the waitlist routes", async () => {
  const t = setup();
  assert.equal((await t.post("/waitlist/", { email: "slash@example.com" })).status, 201);
  assert.equal((await t.post("/waitlist/delete/", { email: "slash@example.com" })).status, 200);
});

test("a repeat sign-up gets the same reply and adds no row (nothing reveals who is listed)", async () => {
  const t = setup();
  await t.json("/waitlist", { email: "again@example.com" });
  const res = await t.json("/waitlist", { email: "AGAIN@example.com" });
  assert.equal(res.status, 201);
  assert.deepEqual(await res.json(), { ok: true, result: "added" });
  assert.equal(t.rows().length, 1);
});

test("honeypot: the bot gets a success reply and nothing is stored", async () => {
  const t = setup();
  for (const value of ["http://spam.example", "x"]) {
    const res = await t.post("/waitlist", { email: "bot@example.com", cs_blank: value }, { accept: "text/html" });
    assert.equal(res.status, 303);
    assert.equal(res.headers.get("location"), "https://claritysources.com/waitlist/?r=added");
  }
  assert.equal(t.rows().length, 0);
  // A field a browser may autofill (the old name) must NOT act as a honeypot: that dropped real sign-ups.
  const human = await t.post("/waitlist", { email: "human@example.com", website: "https://my.site" });
  assert.equal(human.status, 201);
  assert.deepEqual(t.rows().map((r) => r.email), ["human@example.com"]);
});

test("bad addresses are refused and nothing is stored", async () => {
  const t = setup();
  const bad = ["", "no-at-sign", "a@b", "a b@c.com", "a@@b.com", "a@-bad.com", "a@bad-.com", ".a@b.com", "a.@b.com", "a..b@c.com", "a@b..com", "a@b.c", "a@b.c0m", "a@b.com\r\nBcc: x@y.z", "x".repeat(65) + "@b.com", "a@" + "y".repeat(250) + ".com"];
  for (const email of bad) {
    const res = await t.json("/waitlist", { email });
    assert.equal(res.status, 400, JSON.stringify(email));
    assert.equal((await res.json()).error, "invalid_email");
  }
  assert.equal(t.rows().length, 0);
});

test("normalizeEmail trims, lowercases and keeps valid addresses", () => {
  assert.equal(normalizeEmail(" Person@Example.COM "), "person@example.com");
  assert.equal(normalizeEmail("first.last+tag_1@example.co.uk"), "first.last+tag_1@example.co.uk");
  assert.equal(normalizeEmail("a@b.c"), null);
  assert.equal(normalizeEmail(null as unknown as string), null);
});

test("POSTs must come from the site origin", async () => {
  const t = setup();
  const missing = await t.call("/waitlist", { method: "POST", headers: { "content-type": "application/x-www-form-urlencoded" }, body: "email=a@b.co" });
  // A browser form post always carries Origin, so this is the curl case: bounced back, nothing stored.
  assert.equal(missing.status, 303);
  assert.equal(missing.headers.get("location"), "https://claritysources.com/waitlist/?r=forbidden_origin");
  assert.equal(t.rows().length, 0);
  for (const origin of ["https://evil.example", "http://claritysources.com", "https://claritysources.com.evil.example", "null"]) {
    const res = await t.post("/waitlist", { email: "a@b.co" }, { origin });
    assert.equal(res.status, 403, origin);
    assert.equal((await res.json()).error, "forbidden_origin");
    assert.equal(res.headers.get("access-control-allow-origin"), null);
  }
  assert.equal((await t.post("/waitlist", { email: "www@b.co" }, { origin: "https://www.claritysources.com" })).status, 201);
  assert.equal(t.rows().length, 1);
});

test("European sign-ups are refused with 451 until double opt-in exists", async () => {
  const t = setup();
  const req = new Request(API + "/waitlist", { method: "POST", headers: { origin: SITE, "content-type": "application/x-www-form-urlencoded", accept: "application/json" }, body: "email=eu@example.com" });
  Object.assign(req, { cf: { continent: "EU" } });
  const res = (await handle(req, t.env)) as Response;
  assert.equal(res.status, 451);
  assert.equal((await res.json()).error, "region_not_open");
  assert.equal(t.rows().length, 0);
  const us = new Request(API + "/waitlist", { method: "POST", headers: { origin: SITE, "content-type": "application/x-www-form-urlencoded" }, body: "email=us@example.com" });
  Object.assign(us, { cf: { continent: "NA" } });
  assert.equal(((await handle(us, t.env)) as Response).status, 303); // a plain form post is redirected
  assert.deepEqual(t.rows().map((r) => r.email), ["us@example.com"]);
  // Removal is a right, not a sign-up: it works from every region.
  const euDelete = new Request(API + "/waitlist/delete", { method: "POST", headers: { origin: SITE, "content-type": "application/x-www-form-urlencoded", accept: "application/json" }, body: "email=us@example.com" });
  Object.assign(euDelete, { cf: { continent: "EU" } });
  assert.equal(((await handle(euDelete, t.env)) as Response).status, 200);
  assert.equal(t.rows().length, 0);
});

test("the per-hour cap answers 429 with Retry-After", async () => {
  const full = setup();
  full.seed(MAX_PER_HOUR, new Date().toISOString());
  const res = await full.post("/waitlist", { email: "late@example.com" });
  assert.equal(res.status, 429);
  assert.equal(res.headers.get("retry-after"), "3600");
  assert.equal((await res.json()).error, "rate_limited");
  assert.equal(full.rows().length, MAX_PER_HOUR);

  const room = setup();
  room.seed(MAX_PER_HOUR - 1, new Date().toISOString());
  assert.equal((await room.post("/waitlist", { email: "last@example.com" })).status, 201);
});

test("the total cap answers 503 waitlist_full", async () => {
  const t = setup();
  t.seed(MAX_ROWS, new Date(Date.now() - 7_200_000).toISOString()); // two hours old: past the hour cap, kept by the prune
  const res = await t.post("/waitlist", { email: "overflow@example.com" });
  assert.equal(res.status, 503);
  assert.equal((await res.json()).error, "waitlist_full");
  assert.equal(t.rows().length, MAX_ROWS);
});

test("a list full of expired rows clears itself before the cap check", async () => {
  const t = setup();
  t.seed(MAX_ROWS, "2020-01-01T00:00:00.000Z");
  const res = await t.post("/waitlist", { email: "fresh@example.com" });
  assert.equal(res.status, 201);
  assert.deepEqual(t.rows().map((r) => r.email), ["fresh@example.com"]);
});

test("the prune also runs when the sign-up is refused", async () => {
  const t = setup();
  t.seed(MAX_PER_HOUR, new Date().toISOString());
  await t.store.insert({ email: "old@example.com", status: "pending", createdAt: "2020-01-01T00:00:00.000Z", source: null });
  const res = await t.post("/waitlist", { email: "late@example.com" });
  assert.equal(res.status, 429);
  assert.equal(t.rows().length, MAX_PER_HOUR);
  assert.ok(!t.rows().some((r) => r.email === "old@example.com"));
});

test("rows older than 24 months are pruned on the next sign-up attempt", async () => {
  const t = setup();
  t.seed(1, "2020-01-01T00:00:00.000Z");
  await t.json("/waitlist", { email: "fresh@example.com" });
  assert.deepEqual(t.rows().map((r) => r.email), ["fresh@example.com"]);
  const keeps = setup();
  keeps.seed(1, "2024-12-24T05:00:00.000Z"); // one day inside the window at NOW
  await d1WaitlistStore(keeps.db).pruneBefore(new Date("2024-12-23T05:00:00.000Z").toISOString());
  assert.equal(keeps.rows().length, 1);
  assert.equal(NOW.getUTCFullYear(), 2026);
});

test("GET /waitlist has no public count: 405 and nothing to read", async () => {
  const t = setup();
  await t.json("/waitlist", { email: "count1@example.com" });
  await t.json("/waitlist", { email: "count2@example.com" });
  const res = await t.call("/waitlist", { method: "GET" });
  assert.equal(res.status, 405);
  assert.equal(res.headers.get("allow"), "POST, OPTIONS");
  assert.equal(res.headers.get("cache-control"), "no-store");
  const body = await res.text();
  assert.match(body, /method_not_allowed/);
  assert.doesNotMatch(body, /signups|"count"/);
});

test("HEAD /waitlist mirrors GET without a body", async () => {
  const t = setup();
  const res = await t.call("/waitlist", { method: "HEAD" });
  assert.equal(res.status, 405);
  assert.equal(res.headers.get("allow"), "POST, OPTIONS");
  assert.equal(await res.text(), "");
});

test("delete removes an address and says the same thing either way", async () => {
  const t = setup();
  await t.json("/waitlist", { email: "gone@example.com" });
  const first = await t.json("/waitlist/delete", { email: "GONE@example.com" });
  assert.equal(first.status, 200);
  assert.deepEqual(await first.json(), { ok: true, result: "removed" });
  assert.equal(t.rows().length, 0);
  const second = await t.json("/waitlist/delete", { email: "never@example.com" });
  assert.equal(second.status, 200);
  assert.deepEqual(await second.json(), { ok: true, result: "removed" });
  const form = await t.post("/waitlist/delete", { email: "x@y.co" }, { accept: "text/html" });
  assert.equal(form.headers.get("location"), "https://claritysources.com/privacy/?r=removed");
});

test("CORS preflight is answered for the site origin only", async () => {
  const t = setup();
  const ok = await t.call("/waitlist", { method: "OPTIONS", headers: { origin: SITE, "access-control-request-method": "POST" } });
  assert.equal(ok.status, 204);
  assert.equal(ok.headers.get("access-control-allow-origin"), SITE);
  assert.match(ok.headers.get("access-control-allow-methods") ?? "", /POST/);
  const foreign = await t.call("/waitlist", { method: "OPTIONS", headers: { origin: "https://evil.example" } });
  assert.equal(foreign.headers.get("access-control-allow-origin"), null);
});

test("wrong methods and content types are refused", async () => {
  const t = setup();
  const put = await t.call("/waitlist", { method: "PUT", headers: { origin: SITE }, body: "email=a@b.co" });
  assert.equal(put.status, 405);
  assert.equal(put.headers.get("allow"), "POST, OPTIONS");
  assert.equal((await t.call("/waitlist/delete", { method: "GET" })).status, 405);
  const multi = await t.call("/waitlist", { method: "POST", headers: { origin: SITE, "content-type": "multipart/form-data; boundary=x" }, body: "--x--" });
  assert.equal(multi.status, 415);
});

test("bodies over 4 KiB are cut off before parsing", async () => {
  const t = setup();
  const res = await t.call("/waitlist", { method: "POST", headers: { origin: SITE, "content-type": "application/x-www-form-urlencoded", accept: "application/json" }, body: "email=" + "a".repeat(5000) });
  assert.equal(res.status, 413);
  const form = await t.call("/waitlist", { method: "POST", headers: { origin: SITE, "content-type": "application/x-www-form-urlencoded" }, body: "email=" + "a".repeat(5000) });
  assert.equal(form.headers.get("location"), "https://claritysources.com/waitlist/?r=too_large");
});

test("a storage failure answers 503 without details", async () => {
  const broken = { WAITLIST_ENABLED: "true", WAITLIST_DB: { prepare() { throw new Error("D1 unavailable: internal detail"); } } };
  const res = (await handle(new Request(API + "/waitlist", { method: "POST", headers: { origin: SITE, "content-type": "application/x-www-form-urlencoded", accept: "application/json" }, body: "email=a@b.co" }), broken)) as Response;
  assert.equal(res.status, 503);
  const body = await res.text();
  assert.match(body, /store_error/);
  assert.doesNotMatch(body, /internal detail/);
});

test("the data API stays read-only", async () => {
  const t = setup();
  for (const path of ["/health", "/v1/status", "/v1/stations/USW00094728", "/"]) {
    const res = (await t.post(path, { email: "a@b.co" })) as Response;
    assert.equal(res.status, 405, path);
  }
  const stored = await d1WaitlistStore(t.db).insert({ email: "direct@example.com", status: "pending", createdAt: NOW.toISOString(), source: null });
  assert.equal(stored, true);
  assert.equal(await d1WaitlistStore(t.db).insert({ email: "direct@example.com", status: "pending", createdAt: NOW.toISOString(), source: null }), false);
});

test("Workers entry point passes the bindings through", async () => {
  const t = setup();
  const res = (await worker.fetch(new Request(API + "/waitlist", { method: "POST", headers: { origin: SITE, "content-type": "application/x-www-form-urlencoded" }, body: "email=entry@point.com" }), t.env)) as Response;
  assert.equal(res.status, 303);
  assert.deepEqual(t.rows().map((r) => r.email), ["entry@point.com"]);
});
