// Tests for the billing module (Paddle webhook processing; not routed yet).
// Run: node --test worker/test/billing.test.ts (Node >= 22.18). No network, no Paddle account, no real
// secret: signatures are produced with node:crypto as an independent check on the module's Web Crypto code.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createHmac } from "node:crypto";
import { handlePaddleWebhook, isBillingEnabled, processWebhook, webhookSecretFromEnv, MAX_BODY_BYTES } from "../billing/handler.ts";
import { DEFAULT_TOLERANCE_SECONDS, parseSignatureHeader, verifySignature } from "../billing/signature.ts";
import { ALLOWED_EVENT_TYPES, EVENT_STATUSES } from "../billing/events.ts";
import {
  ENTITLEMENT_STATUSES,
  STATE_KEYS,
  grantsAccess,
  isTransitionAllowed,
  memoryKvStore,
  kvNamespaceStore,
  type Entitlement,
  type EntitlementStatus,
} from "../billing/store.ts";
import { memoryKeyStore, type KeyStore } from "../billing/keystore.ts";
import { memoryNoticeSink } from "../billing/deps.ts";
import { CATALOG, catalogGaps, highestPlan, planForPrice } from "../billing/plans.ts";

/** Fake, tests only. Never a real Paddle secret. */
const SECRET = "paddle-test-secret-not-real";
const NOW = Date.parse("2026-12-25T12:00:00.000Z");
const API = "https://api.claritysources.com";
/** The subscription and customer that the Paddle sample payloads are about. */
const SUB = "sub_01hv8x29kz0t586xy6zn1a62ny";
const CUSTOMER = "ctm_01hv6y1jedq4p1n0yqn5ba3ky4";

const SUBSCRIPTION_FIXTURES = {
  "subscription-created": "active",
  "subscription-activated": "active",
  "subscription-updated": "active",
  "subscription-trialing": "trialing",
  "subscription-past-due": "past_due",
  "subscription-paused": "paused",
  "subscription-resumed": "active",
  "subscription-canceled": "canceled",
} as const satisfies Record<string, EntitlementStatus>;
const OTHER_FIXTURES = ["transaction-completed", "adjustment-created", "adjustment-updated", "customer-updated"];
const ALL_FIXTURES = [...Object.keys(SUBSCRIPTION_FIXTURES), ...OTHER_FIXTURES];

const fixture = (name: string) => readFileSync(new URL(`../billing/fixtures/${name}.json`, import.meta.url), "utf8");
const eventIdOf = (name: string) => JSON.parse(fixture(name)).event_id as string;

/** Signs exactly the way the Paddle docs describe: HMAC-SHA256 over `${ts}:${body}`, lowercase hex. */
function sign(bodyText: string, { tsSec = Math.floor(NOW / 1000), secret = SECRET } = {}): string {
  return `ts=${tsSec};h1=${createHmac("sha256", secret).update(`${tsSec}:${bodyText}`).digest("hex")}`;
}

/** The same sample payload with a different `occurred_at` (the envelope field events are ordered by). */
function retimed(name: string, occurredAt: string): string {
  return JSON.stringify({ ...JSON.parse(fixture(name)), occurred_at: occurredAt });
}

/** The event type and status of every fixture, as written in the envelope and entity. */
function priceIdsIn(name: string): string[] {
  const data = JSON.parse(fixture(name)).data;
  const ids: string[] = [];
  for (const item of data.items ?? []) {
    const price = item?.price ?? item;
    if (typeof price?.id === "string" && price.id.startsWith("pri_")) ids.push(price.id);
  }
  return ids;
}

/** Maps every price id in the fixtures to Pro, so plan mapping runs on real payload shapes. */
const FIXTURE_CATALOG = [...new Set(ALL_FIXTURES.flatMap(priceIdsIn))].map((priceId) => ({
  plan: "pro" as const,
  productId: "pro_" + "0".repeat(26),
  priceId,
  note: "test-only mapping of a Paddle sample price",
}));

function setup(envOverrides: Record<string, string | undefined> = {}) {
  const store = memoryKvStore(() => NOW);
  const keys = memoryKeyStore();
  const notices = memoryNoticeSink();
  const env = { BILLING_ENABLED: "true", PADDLE_WEBHOOK_SECRET: SECRET, ...envOverrides };
  const deps = {
    nowMs: () => NOW,
    secret: webhookSecretFromEnv(env),
    toleranceSeconds: DEFAULT_TOLERANCE_SECONDS,
    store,
    keys,
    notices,
    catalog: FIXTURE_CATALOG,
  };
  /** `header === undefined` signs the body; pass a string or null to control the header. */
  const send = (bodyText: string, header?: string | null) =>
    processWebhook(
      { header: header === undefined ? sign(bodyText) : header, body: new TextEncoder().encode(bodyText) },
      env,
      deps,
    );
  const sendFixture = (name: string, header?: string | null) => send(fixture(name), header);
  const entitlement = (subscriptionId: string = SUB) =>
    (store.dump()[STATE_KEYS.subscription(subscriptionId)] ?? null) as Entitlement | null;
  const puts = () => store.calls.filter((call) => call.startsWith("put")).length;
  return { store, keys, notices, env, deps, send, sendFixture, entitlement, puts };
}

/* ------------------------------------------------------------------ flag and secret */

test('isBillingEnabled is off unless BILLING_ENABLED is exactly "true"', () => {
  assert.equal(isBillingEnabled({}), false);
  assert.equal(isBillingEnabled(undefined), false);
  for (const value of ["false", "TRUE", "True", "1", "yes", "", " true"]) {
    assert.equal(isBillingEnabled({ BILLING_ENABLED: value }), false, JSON.stringify(value));
  }
  assert.equal(isBillingEnabled({ BILLING_ENABLED: "true" }), true);
});

test("the webhook secret is read from PADDLE_WEBHOOK_SECRET and no other name", () => {
  assert.deepEqual(webhookSecretFromEnv({ PADDLE_WEBHOOK_SECRET: "abc" }), new TextEncoder().encode("abc"));
  assert.equal(webhookSecretFromEnv({ PADDLE_SANDBOX_WEBHOOK_SECRET: "abc" }), null, "the other name is not read");
  assert.equal(webhookSecretFromEnv({ PADDLE_WEBHOOK_SECRET: "" }), null, "empty is not configured");
  assert.equal(webhookSecretFromEnv({}), null);
});

/* ------------------------------------------------------------------ signature */

const SIGNED_TEXT = fixture("subscription-activated");
const SIGNED_BODY = new TextEncoder().encode(SIGNED_TEXT);
const SECRET_BYTES = new TextEncoder().encode(SECRET);
const verify = (header: string | null, nowMs = NOW) =>
  verifySignature({ header, body: SIGNED_BODY, secret: SECRET_BYTES, nowMs, toleranceSeconds: DEFAULT_TOLERANCE_SECONDS });
const edge = DEFAULT_TOLERANCE_SECONDS + 1;

test("verifySignature: a signature computed with node:crypto passes", async () => {
  assert.equal(DEFAULT_TOLERANCE_SECONDS, 5, "the documented SDK default");
  assert.equal(await verify(sign(SIGNED_TEXT)), "ok");
});

test("verifySignature: a bad signature is rejected", async () => {
  const [ts, h1] = sign(SIGNED_TEXT).split(";");
  const oneCharacterOff = h1.slice(0, -1) + (h1.endsWith("0") ? "1" : "0");
  assert.equal(await verify(`${ts};${oneCharacterOff}`), "bad_signature", "one character changed");
  assert.equal(await verify(sign(SIGNED_TEXT, { secret: "a-different-secret" })), "bad_signature", "wrong secret");
  assert.equal(await verify(sign(fixture("subscription-updated"))), "bad_signature", "signature of another body");
  assert.equal(await verify(null), "bad_signature", "header missing");
  assert.equal(await verify("garbage"), "bad_signature");
  assert.equal(await verify(`ts=${ts};h1=${"0".repeat(64)}`), "bad_signature");
  assert.equal(await verify(`${h1}`), "bad_signature", "no timestamp");
});

test("verifySignature: a stale ts is rejected", async () => {
  const tsSec = Math.floor(NOW / 1000);
  assert.equal(await verify(sign(SIGNED_TEXT, { tsSec: tsSec - DEFAULT_TOLERANCE_SECONDS })), "ok", "inside the window");
  assert.equal(await verify(sign(SIGNED_TEXT, { tsSec: tsSec - edge })), "stale_timestamp", "just outside the window");
  assert.equal(await verify(sign(SIGNED_TEXT, { tsSec: 12345 })), "stale_timestamp", "years old");
});

test("verifySignature: a future-dated ts is rejected", async () => {
  const tsSec = Math.floor(NOW / 1000);
  assert.equal(await verify(sign(SIGNED_TEXT, { tsSec: tsSec + DEFAULT_TOLERANCE_SECONDS })), "ok", "inside the window");
  assert.equal(await verify(sign(SIGNED_TEXT, { tsSec: tsSec + edge })), "stale_timestamp", "just outside the window");
  assert.equal(await verify(sign(SIGNED_TEXT, { tsSec: tsSec + 3600 })), "stale_timestamp", "an hour ahead");
});

test("verifySignature: the window is measured against the clock from deps, not the wall clock", async () => {
  const tsSec = Math.floor(NOW / 1000);
  const header = sign(SIGNED_TEXT, { tsSec });
  assert.equal(await verify(header, NOW), "ok", "pinned clock matches the signature");
  assert.equal(await verifySignature({ header, body: SIGNED_BODY, secret: SECRET_BYTES, nowMs: NOW + edge * 1000, toleranceSeconds: 5 }), "stale_timestamp");
});

test("verifySignature: during a secret rotation any one of several h1 values passes", async () => {
  const tsSec = Math.floor(NOW / 1000);
  const current = sign(SIGNED_TEXT, { tsSec });
  const outgoing = sign(SIGNED_TEXT, { tsSec, secret: "outgoing-secret" });
  assert.equal(await verify(`${current};${outgoing.split(";")[1]}`), "ok", "current secret first");
  assert.equal(await verify(`${outgoing};${current.split(";")[1]}`), "ok", "outgoing secret first");
  const other = sign(SIGNED_TEXT, { tsSec, secret: "neither-secret" });
  assert.equal(await verify(`${other};${other.split(";")[1]}`), "bad_signature", "no match on any");
  assert.equal(parseSignatureHeader("ts=1;h1=zz"), null, "h1 must be hex");
  assert.equal(parseSignatureHeader("ts=1;ts=2;h1=" + "a".repeat(64)), null, "one ts only");
  assert.equal(parseSignatureHeader("x".repeat(600)), null, "oversized header");
});

test("verifySignature: with no secret the answer is not_configured, never ok", async () => {
  const header = sign(SIGNED_TEXT);
  assert.equal(await verifySignature({ header, body: SIGNED_BODY, secret: null, nowMs: NOW, toleranceSeconds: 5 }), "not_configured");
  assert.equal(await verifySignature({ header, body: SIGNED_BODY, secret: new Uint8Array(0), nowMs: NOW, toleranceSeconds: 5 }), "not_configured");
});

/* ------------------------------------------------------------------ handler: trust */

test("handler: a valid signature passes and the event is applied", async () => {
  const s = setup();
  assert.deepEqual(await s.sendFixture("subscription-activated"), { status: 200, kind: "applied" });
  assert.equal(s.entitlement().status, "active");
  const marker = s.store.dump()[STATE_KEYS.event(eventIdOf("subscription-activated"))] as { event_id: string };
  assert.equal(marker.event_id, eventIdOf("subscription-activated"), "the event id is marked processed");
});

test("handler: a bad signature is rejected with 401 and changes nothing", async () => {
  const s = setup();
  const [ts, h1] = sign(SIGNED_TEXT).split(";");
  const oneCharacterOff = h1.slice(0, -1) + (h1.endsWith("0") ? "1" : "0");
  assert.deepEqual(await s.send(SIGNED_TEXT, `${ts};${oneCharacterOff}`), { status: 401, kind: "bad_signature" });
  assert.deepEqual(await s.send(SIGNED_TEXT, sign(SIGNED_TEXT, { secret: "wrong" })), { status: 401, kind: "bad_signature" });
  // The original signature over a body that was re-encoded afterwards (extra whitespace) is not valid.
  const reEncoded = SIGNED_TEXT.replace('"event_type"', ' "event_type"');
  assert.notEqual(reEncoded, SIGNED_TEXT);
  assert.deepEqual(await s.send(reEncoded, sign(SIGNED_TEXT)), { status: 401, kind: "bad_signature" });
  assert.deepEqual(await s.send(SIGNED_TEXT, null), { status: 401, kind: "bad_signature" });
  assert.deepEqual(s.store.calls, [], "the store is not touched at all");
  assert.deepEqual(s.keys.calls, []);
  assert.deepEqual(s.store.dump(), {});
});

test("handler: stale and future-dated timestamps are rejected with 401 and change nothing", async () => {
  const s = setup();
  const tsSec = Math.floor(NOW / 1000);
  const stale = await s.send(SIGNED_TEXT, sign(SIGNED_TEXT, { tsSec: tsSec - edge }));
  const future = await s.send(SIGNED_TEXT, sign(SIGNED_TEXT, { tsSec: tsSec + edge }));
  assert.deepEqual(stale, { status: 401, kind: "stale_timestamp" });
  assert.deepEqual(future, { status: 401, kind: "stale_timestamp" });
  assert.deepEqual(s.store.calls, []);
  assert.deepEqual(s.keys.calls, []);
});

test("handler: a signed body that is not a valid event answers 400 and writes nothing", async () => {
  const s = setup();
  assert.deepEqual(await s.send("not json"), { status: 400, kind: "bad_payload" });
  assert.deepEqual(await s.send("{}"), { status: 400, kind: "bad_payload" });
  const truncated = JSON.stringify({ ...JSON.parse(SIGNED_TEXT), event_id: "../../etc" });
  assert.deepEqual(await s.send(truncated), { status: 400, kind: "bad_payload" }, "ids cannot carry store-key syntax");
  assert.deepEqual(await s.send(SIGNED_TEXT.padEnd(MAX_BODY_BYTES + 1, " ")), { status: 413, kind: "too_large" });
  assert.deepEqual(s.store.calls, []);
});

/* ------------------------------------------------------------------ handler: state */

test("each subscription fixture normalizes to the expected entitlement state", async () => {
  for (const [name, status] of Object.entries(SUBSCRIPTION_FIXTURES)) {
    const s = setup();
    const data = JSON.parse(fixture(name)).data;
    assert.deepEqual(await s.sendFixture(name), { status: 200, kind: "applied" }, name);
    const got = s.entitlement(data.id);
    assert.ok(got, name);
    assert.equal(got.subscription_id, data.id, name);
    assert.equal(got.customer_id, data.customer_id, name);
    assert.equal(got.status, status, `${name}: status`);
    assert.equal(got.plan, "pro", `${name}: plan`);
    assert.equal(got.current_period_end, data.current_billing_period?.ends_at ?? null, `${name}: current_period_end`);
    assert.equal(got.updated_utc, "2026-12-25T12:00:00.000Z", `${name}: updated_utc comes from the pinned clock`);
    assert.ok(Math.abs(got.occurred_at_ms - Date.parse(JSON.parse(fixture(name)).occurred_at)) <= 1, `${name}: occurred_at`);
    if (grantsAccess(status)) {
      assert.equal(got.key_id, "key_test_0001", `${name}: one key`);
      assert.equal(s.keys.keys.get(data.customer_id)?.state, "active", `${name}: the key serves`);
    } else {
      // First seen as paused or canceled: there is nothing to provision and no key to suspend.
      assert.equal(got.key_id, null, `${name}: no key`);
      assert.equal(s.keys.keys.get(data.customer_id), undefined, `${name}: nothing is issued`);
      assert.deepEqual(s.keys.calls, [], `${name}: the key store is not called`);
    }
    for (const value of Object.values(got)) {
      assert.ok(typeof value !== "string" || !value.includes("@"), `${name}: no e-mail address is stored`);
    }
    const stored = JSON.stringify(s.store.dump());
    assert.ok(!stored.includes("Gillian") && !stored.includes("example.com"), `${name}: no customer data is stored`);
  }
});

test("transaction.completes provisions; adjustments and customers are only acknowledged", async () => {
  const t = setup();
  assert.deepEqual(await t.sendFixture("transaction-completed"), { status: 200, kind: "applied" });
  assert.equal(t.entitlement().status, "active", "a completed first payment is an active entitlement");

  for (const name of ["adjustment-created", "adjustment-updated", "customer-updated"]) {
    const s = setup();
    assert.deepEqual(await s.sendFixture(name), { status: 200, kind: "observed" }, name);
    assert.deepEqual(s.store.dump(), {}, `${name}: no state, no processed marker`);
    assert.deepEqual(s.keys.calls, [], `${name}: no key store call`);
  }
  const a = setup();
  await a.sendFixture("adjustment-created");
  const kinds = a.notices.notices.map((notice) => notice.kind);
  assert.deepEqual(kinds, ["adjustment_unhandled"], "a refund is recorded as an owner notice, not silently dropped");
});

test("unknown event type is ignored with no state change", async () => {
  const s = setup();
  const original = JSON.parse(SIGNED_TEXT);
  for (const eventType of ["subscription.nonexistent", "payout.paid", "product.created", "customer.deleted"]) {
    const text = JSON.stringify({ ...original, event_type: eventType });
    assert.deepEqual(await s.send(text), { status: 200, kind: "ignored" }, eventType);
  }
  assert.deepEqual(s.store.calls, [], "nothing is read or written");
  assert.deepEqual(s.keys.calls, []);
  assert.deepEqual(s.notices.notices, []);
});

test("duplicate event id is a no-op", async () => {
  const s = setup();
  await s.sendFixture("subscription-activated");
  const before = s.store.dump();
  const keyCalls = s.keys.calls.length;
  const puts = s.puts();
  assert.deepEqual(await s.sendFixture("subscription-activated"), { status: 200, kind: "duplicate" });
  assert.deepEqual(await s.sendFixture("subscription-activated"), { status: 200, kind: "duplicate" });
  assert.deepEqual(s.store.dump(), before, "state is unchanged");
  assert.equal(s.puts(), puts, "nothing is written");
  assert.equal(s.keys.calls.length, keyCalls, "the key store is not called");
});

test('flag off: the handler does nothing to the store or the key store', async () => {
  for (const flag of [undefined, "false", "1", "TRUE"]) {
    const s = setup({ BILLING_ENABLED: flag });
    assert.deepEqual(await s.sendFixture("subscription-activated"), { status: 404, kind: "disabled" }, String(flag));
    assert.deepEqual(await s.sendFixture("transaction-completed"), { status: 404, kind: "disabled" });
    // Even an unsigned or stale delivery is not looked at while the flag is off.
    assert.deepEqual(await s.send(SIGNED_TEXT, null), { status: 404, kind: "disabled" });
    assert.deepEqual(s.store.calls, [], "no store access");
    assert.deepEqual(s.keys.calls, []);
    assert.deepEqual(s.notices.notices, []);
  }
});

test("transaction.completed drives provisioning exactly once through the KeyStore", async () => {
  const s = setup();
  const text = fixture("transaction-completed");
  assert.deepEqual(await s.send(text), { status: 200, kind: "applied" });
  const of = (op: string) => s.keys.calls.filter((call) => call.op === op);
  assert.deepEqual(of("issue"), [{ op: "issue", customerId: CUSTOMER, plan: "pro" }]);
  assert.deepEqual(of("setPlan"), [{ op: "setPlan", keyId: "key_test_0001", plan: "pro" }]);
  assert.equal(s.keys.keys.get(CUSTOMER)?.state, "active");

  assert.deepEqual(await s.send(text), { status: 200, kind: "duplicate" }, "a redelivery");
  assert.equal(s.keys.calls.length, 2, "no further key store call");

  assert.deepEqual(await s.sendFixture("subscription-updated"), { status: 200, kind: "applied" }, "a later subscription event");
  assert.equal(of("issue").length, 1, "still one issue");
  assert.equal(of("setPlan").length, 1, "still one setPlan");
  assert.equal(s.keys.keys.size, 1, "one key for the customer");
  assert.equal(s.entitlement().status, "active");
});

test("an invalid state transition is rejected", async () => {
  const s = setup();
  await s.sendFixture("subscription-canceled");
  assert.equal(s.entitlement().status, "canceled");
  const before = s.store.dump();
  const keyCalls = s.keys.calls.length;
  // Newer snapshots claiming the subscription is back: canceled is final.
  for (const name of ["subscription-paused", "subscription-resumed", "subscription-past-due"]) {
    assert.deepEqual(await s.sendFixture(name), { status: 422, kind: "rejected", reason: "invalid_transition" }, name);
  }
  assert.deepEqual(await s.send(retimed("subscription-activated", "2026-06-01T00:00:00.000Z")), {
    status: 422,
    kind: "rejected",
    reason: "invalid_transition",
  });
  assert.deepEqual(s.store.dump(), before, "the stored state is unchanged");
  assert.equal(s.keys.calls.length, keyCalls, "the key store is not called");
  assert.equal(s.store.dump()[STATE_KEYS.event(eventIdOf("subscription-paused"))], undefined, "a rejection is not acknowledged");
});

test("a payload whose status contradicts its event type, or an unknown status, is rejected", async () => {
  const s = setup();
  const base = JSON.parse(SIGNED_TEXT);
  const rewrite = (patch: Record<string, unknown>) => sign(JSON.stringify({ ...base, data: { ...base.data, ...patch } }));
  assert.deepEqual(await processWebhook({ header: rewrite({ status: "paused" }), body: new TextEncoder().encode(JSON.stringify({ ...base, data: { ...base.data, status: "paused" } })) }, s.env, s.deps), {
    status: 422,
    kind: "rejected",
    reason: "status_mismatch",
  });
  const fresh = JSON.parse(SIGNED_TEXT);
  const unknown = JSON.stringify({ ...fresh, data: { ...fresh.data, status: "brand_new_status" } });
  assert.deepEqual(await s.send(unknown), { status: 422, kind: "rejected", reason: "unknown_status" });
  assert.deepEqual(s.notices.notices.map((notice) => notice.kind), ["unknown_subscription_status"], "the owner hears about it");
  assert.deepEqual(s.entitlement(), null);
  assert.deepEqual(s.keys.calls, []);
});

test("an older out-of-order snapshot never rolls state back", async () => {
  const s = setup();
  await s.sendFixture("subscription-canceled"); // 2024-04-12T11:24:55Z
  const before = s.store.dump();
  assert.deepEqual(await s.sendFixture("subscription-activated"), { status: 200, kind: "superseded" }); // 2024-04-12T10:18:49Z
  assert.deepEqual(s.store.dump(), before, "the newer canceled state stands");
  assert.equal(s.keys.calls.filter((call) => call.op === "setPlan").length, 0, "the key is not switched back on");
});

test("paused and canceled suspend the key; a later resume serves it again", async () => {
  const s = setup();
  const keyState = () => s.keys.keys.get(CUSTOMER)?.state;
  await s.sendFixture("subscription-activated");
  assert.equal(keyState(), "active");
  await s.sendFixture("subscription-paused");
  assert.equal(s.entitlement().status, "paused");
  assert.equal(keyState(), "suspended");
  await s.sendFixture("subscription-resumed");
  assert.equal(s.entitlement().status, "active");
  assert.equal(keyState(), "active");
  await s.sendFixture("subscription-past-due");
  assert.equal(s.entitlement().status, "past_due");
  assert.equal(keyState(), "active", "past_due keeps access");
  await s.send(retimed("subscription-canceled", "2026-06-01T00:00:00.000Z"));
  assert.equal(s.entitlement().status, "canceled");
  assert.equal(keyState(), "suspended");
  assert.equal(s.keys.keys.size, 1, "one key throughout");
  // Resuming goes through `issue` again: by contract it returns the same key, so a retry after a
  // partial failure converges. Only status changes reach the key store; the past_due event did not.
  const ops = s.keys.calls.map((call) => call.op);
  assert.deepEqual(ops, ["issue", "setPlan", "suspend", "issue", "setPlan", "suspend"]);
});

test("an unmapped price never provisions and raises an owner notice", async () => {
  const s = setup();
  s.deps.catalog = [];
  assert.deepEqual(await s.sendFixture("subscription-activated"), { status: 200, kind: "applied" });
  assert.equal(s.entitlement().plan, null);
  assert.deepEqual(s.keys.calls, [], "no key is issued without a plan");
  assert.deepEqual(s.notices.notices.map((notice) => notice.kind), ["unmapped_price"]);

  const t = setup();
  t.deps.catalog = [];
  assert.deepEqual(await t.sendFixture("transaction-completed"), { status: 200, kind: "observed" });
  assert.deepEqual(t.keys.calls, []);
});

test("with the shipped placeholder catalog nothing maps to a plan", async () => {
  assert.ok(catalogGaps(CATALOG).length > 0, "the placeholders are reported as gaps");
  for (const entry of CATALOG) assert.equal(planForPrice(CATALOG, entry.priceId), null, "a placeholder price maps nothing");
  const s = setup();
  s.deps.catalog = CATALOG;
  await s.sendFixture("subscription-activated");
  assert.deepEqual(s.keys.calls, []);
  assert.equal(s.entitlement().plan, null);
});

test("with several recurring prices the highest mapped plan wins", async () => {
  const s = setup();
  const [first, second] = priceIdsIn("subscription-activated");
  s.deps.catalog = [
    { plan: "hobby", productId: "pro_" + "0".repeat(26), priceId: first, note: "test" },
    { plan: "pro", productId: "pro_" + "1".repeat(26), priceId: second, note: "test" },
  ];
  await s.sendFixture("subscription-activated");
  assert.equal(s.entitlement().plan, "pro");
  assert.equal(s.keys.keys.get(CUSTOMER)?.plan, "pro");
  assert.equal(highestPlan(["hobby", "pro", "hobby"]), "pro");
  s.deps.catalog = [{ plan: "hobby", productId: "pro_" + "0".repeat(26), priceId: first, note: "test" }];
  await s.sendFixture("subscription-updated");
  assert.equal(s.entitlement().plan, "hobby", "a later snapshot can lower the plan");
  assert.equal(s.keys.keys.get(CUSTOMER)?.plan, "hobby");
});

/* ------------------------------------------------------------------ failure paths */

test("a missing secret, state store or key store answers 503 and writes nothing", async () => {
  const noSecret = setup({ PADDLE_WEBHOOK_SECRET: undefined });
  assert.deepEqual(await noSecret.sendFixture("subscription-activated"), { status: 503, kind: "not_configured" });
  assert.deepEqual(noSecret.store.calls, []);

  const noStores = setup();
  noStores.deps.store = null;
  noStores.deps.keys = null;
  assert.deepEqual(await noStores.sendFixture("subscription-activated"), { status: 503, kind: "not_configured" });

  const noKeys = setup();
  noKeys.deps.keys = null;
  assert.deepEqual(await noKeys.sendFixture("subscription-activated"), { status: 503, kind: "not_configured" });
  assert.deepEqual(noKeys.store.calls, [], "the state store is not written without a key store");
});

test("a provisioning failure is not acknowledged, leaves no marker, and the retry converges", async () => {
  const s = setup();
  const real = s.keys;
  let attempts = 0;
  const flaky: KeyStore = {
    ...real,
    async issue(customerId: string, plan: "hobby" | "pro") {
      attempts += 1;
      if (attempts === 1) throw new Error("key store down");
      return real.issue(customerId, plan);
    },
  };
  s.deps.keys = flaky;
  const text = fixture("transaction-completed");
  assert.deepEqual(await s.send(text), { status: 503, kind: "store_unavailable" });
  assert.equal(s.store.dump()[STATE_KEYS.event(eventIdOf("transaction-completed"))], undefined, "no processed marker");
  assert.equal(s.entitlement(), null, "no entitlement without a key");

  assert.deepEqual(await s.send(text), { status: 200, kind: "applied" }, "Paddle's redelivery is processed again");
  assert.equal(attempts, 2);
  assert.equal(s.keys.calls.filter((call) => call.op === "issue").length, 1, "exactly one key exists");
  assert.equal(s.keys.keys.size, 1);
});

test("a state store failure after provisioning is not acknowledged either", async () => {
  const s = setup();
  const real = s.store;
  s.deps.store = { ...real, put: async () => { throw new Error("kv unavailable"); } };
  assert.deepEqual(await s.sendFixture("subscription-activated"), { status: 503, kind: "store_unavailable" });
  assert.equal(s.entitlement(), null);
});

/* ------------------------------------------------------------------ rules and entry point */

test("the allowlist is exactly the handled types, and each has a fixture", () => {
  assert.deepEqual(
    [...ALLOWED_EVENT_TYPES].sort(),
    [...ALL_FIXTURES.map((name) => JSON.parse(fixture(name)).event_type as string)].sort(),
  );
  for (const name of ALL_FIXTURES) assert.ok(ALLOWED_EVENT_TYPES.has(JSON.parse(fixture(name)).event_type), name);
  assert.equal(ALLOWED_EVENT_TYPES.has("subscription.nonexistent"), false);
  assert.deepEqual(Object.keys(EVENT_STATUSES).sort(), ["subscription.activated", "subscription.canceled", "subscription.past_due", "subscription.paused", "subscription.resumed", "subscription.trialing"]);
});

test("entitlement rules: canceled is final and access follows the documented status table", () => {
  assert.deepEqual([...ENTITLEMENT_STATUSES].sort(), ["active", "canceled", "past_due", "paused", "trialing"]);
  for (const to of ENTITLEMENT_STATUSES) {
    assert.equal(isTransitionAllowed("canceled", to), to === "canceled", `canceled -> ${to}`);
    assert.equal(isTransitionAllowed(null, to), true, `no record -> ${to}`);
  }
  for (const from of ["active", "trialing", "past_due", "paused"] as const) {
    for (const to of ENTITLEMENT_STATUSES) assert.equal(isTransitionAllowed(from, to), true, `${from} -> ${to}`);
  }
  assert.deepEqual(ENTITLEMENT_STATUSES.filter(grantsAccess), ["active", "trialing", "past_due"]);
});

test("the Cloudflare KV adapter maps calls and enforces the minimum TTL", async () => {
  const calls: unknown[][] = [];
  const ns = {
    async get(key: string, type: string) { calls.push(["get", key, type]); return { a: 1 }; },
    async put(key: string, value: string, options?: unknown) { calls.push(["put", key, value, options]); },
    async delete(key: string) { calls.push(["delete", key]); },
  };
  const store = kvNamespaceStore(ns);
  assert.deepEqual(await store.get("k"), { a: 1 });
  await store.put("k", { a: 1 }, { ttlSeconds: 5 });
  await store.put("k", { a: 1 });
  await store.delete("k");
  assert.deepEqual(calls, [["get", "k", "json"], ["put", "k", '{"a":1}', { expirationTtl: 60 }], ["put", "k", '{"a":1}', undefined], ["delete", "k"]]);
});

test("handlePaddleWebhook reads the raw body and the header, and answers 404 while disabled", async () => {
  const s = setup();
  const post = (text: string, header: string) =>
    new Request(API + "/webhooks/paddle", { method: "POST", body: text, headers: { "content-type": "application/json", "Paddle-Signature": header } });
  const res = await handlePaddleWebhook(post(SIGNED_TEXT, sign(SIGNED_TEXT)), s.env, s.deps);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.deepEqual(await res.json(), { status: "applied" });

  const bad = await handlePaddleWebhook(post(SIGNED_TEXT, "ts=1;h1=" + "0".repeat(64)), s.env, s.deps);
  assert.equal(bad.status, 401);
  const body = await bad.text();
  assert.ok(!body.includes(SECRET) && !body.includes("h1="), "the response carries neither the secret nor the signature");

  const off = await handlePaddleWebhook(post(SIGNED_TEXT, sign(SIGNED_TEXT)), { BILLING_ENABLED: "false" }, s.deps);
  assert.equal(off.status, 404);
});
