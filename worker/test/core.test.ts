// Contract tests for the Worker core. Run: node --test worker/test/core.test.ts (Node >= 22.18).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { handle, VERSION, SERVICE } from "../core.ts";
import worker from "../index.ts";

const BASE = "https://api.claritysources.com";
const get = (path: string, init: RequestInit = {}) => handle(new Request(BASE + path, init));

test("GET /health is 200, uncached JSON with the service identity", async () => {
  const res = get("/health");
  assert.equal(res.status, 200);
  assert.match(res.headers.get("content-type") ?? "", /^application\/json/);
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.service, SERVICE);
  assert.equal(body.version, VERSION);
  assert.equal(body.dataset, "pre-launch");
  assert.ok(!Number.isNaN(Date.parse(body.time)), "time is an ISO timestamp");
});

test("GET / lists the live endpoints and points at the docs", async () => {
  const body = await get("/").json();
  assert.equal(body.docs, "https://claritysources.com/docs/");
  assert.ok(body.endpoints.includes("/health"));
  assert.equal(body.disclaimer, "Not affiliated with any government agency.");
});

test("trailing slashes are tolerated", async () => {
  assert.equal(get("/health/").status, 200);
  assert.equal(get("/v1/status/").status, 200);
});

test("GET /v1/status reports the dataset as unpublished and stale", async () => {
  const res = get("/v1/status");
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("x-data-stale"), "true");
  const body = await res.json();
  assert.equal(body.dataset.published, false);
  assert.equal(body.dataset.stations, 0);
  assert.equal(body.dataset.last_updated, null);
});

test("station route answers 503 dataset_not_published (never fake data)", async () => {
  const res = get("/v1/stations/USW00094728");
  assert.equal(res.status, 503);
  assert.equal(res.headers.get("retry-after"), "86400");
  assert.equal(res.headers.get("x-data-stale"), "true");
  const body = await res.json();
  assert.equal(body.error, "dataset_not_published");
  assert.equal("data" in body, false);
});

test("invalid station IDs are rejected with 400", async () => {
  for (const bad of ["abc", "TOO_LONG_STATION_ID_X", "has%20space1", "bad!id12", "a".repeat(12)]) {
    const res = get("/v1/stations/" + bad);
    assert.equal(res.status, 400, bad);
    assert.equal((await res.json()).error, "invalid_station_id");
  }
});

test("unknown paths are JSON 404", async () => {
  for (const p of ["/nope", "/v1", "/v1/stations", "/v1/stations/USW00094728/extra"]) {
    const res = get(p);
    assert.equal(res.status, 404, p);
    assert.equal((await res.json()).error, "not_found");
  }
});

test("write methods are refused with 405 and an Allow header", async () => {
  for (const method of ["POST", "PUT", "DELETE", "PATCH"]) {
    const res = get("/health", { method });
    assert.equal(res.status, 405, method);
    assert.equal(res.headers.get("allow"), "GET, HEAD, OPTIONS");
  }
});

test("OPTIONS returns 204 with CORS headers", () => {
  const res = get("/v1/status", { method: "OPTIONS" });
  assert.equal(res.status, 204);
  assert.equal(res.headers.get("access-control-allow-origin"), "*");
  assert.match(res.headers.get("access-control-allow-methods") ?? "", /GET/);
});

test("HEAD mirrors GET headers without a body", async () => {
  const res = get("/health", { method: "HEAD" });
  assert.equal(res.status, 200);
  assert.equal(await res.text(), "");
  assert.equal(res.headers.get("cache-control"), "no-store");
});

test("API responses are never indexable", () => {
  assert.match(get("/health").headers.get("x-robots-tag") ?? "", /noindex/);
});

test("no response leaks internal placeholders or retired branding", async () => {
  for (const p of ["/", "/health", "/v1/status", "/v1/stations/USW00094728", "/nope"]) {
    const text = await get(p).text();
    assert.doesNotMatch(text, /PENDING-PRIMARY-QUOTE|open[l]edger/i, p);
  }
});

test("Workers entry point delegates to the core", async () => {
  const res = worker.fetch(new Request(BASE + "/health"));
  assert.equal(res.status, 200);
  assert.equal((await res.json()).ok, true);
});

// The docs page must show what the API really returns (keeps docs and code from drifting).
test("docs examples match the live Worker responses", async () => {
  const html = readFileSync(new URL("../../site/public/docs/index.html", import.meta.url), "utf8");
  const blocks = [...html.matchAll(/<pre><code>([\s\S]*?)<\/code><\/pre>/g)].map((m) => m[1]);
  const example = (path: string) => {
    const block = blocks.find((b) => b.split("\n")[0].trim() === "curl " + BASE + path || b.split("\n")[0].trim() === "curl -i " + BASE + path);
    assert.ok(block, "docs has an example for " + path);
    return block as string;
  };
  const jsonOf = (block: string) => JSON.parse(block.slice(block.indexOf("{"), block.lastIndexOf("}") + 1));

  const health = jsonOf(example("/health"));
  const liveHealth = await get("/health").json();
  assert.deepEqual({ ...health, time: "" }, { ...liveHealth, time: "" });

  assert.deepEqual(jsonOf(example("/v1/status")), await get("/v1/status").json());

  const station = example("/v1/stations/USW00094728");
  const live = get("/v1/stations/USW00094728");
  assert.deepEqual(jsonOf(station), await live.json());
  assert.match(station, /HTTP\/2 503/);
  assert.match(station, new RegExp("retry-after: " + live.headers.get("retry-after")));
  assert.match(station, /x-data-stale: true/);
});
