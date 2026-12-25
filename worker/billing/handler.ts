/**
 * Paddle webhook processing for the billing module. NOT ROUTED YET: nothing in `worker/index.ts`
 * calls this. The route (POST /webhooks/paddle) and its bindings are wired in a later run, on top of
 * a synced main.
 *
 * Checks run in this order, and each can end the request before anything is read or written:
 *   1. BILLING_ENABLED  -> 404. No signature check, no store access, nothing.
 *   2. configuration    -> 503 when the secret, the state store or the key store is missing.
 *   3. signature        -> 401. The request is not trusted: nothing from it is parsed or stored.
 *   4. allowlist        -> unknown event types are acknowledged (200) and ignored.
 *   5. idempotency      -> an event id seen before is acknowledged (200) and not processed again.
 *   6. apply            -> entitlement transition and provisioning. The event id is marked
 *                          processed only AFTER everything succeeded, so a failed delivery is
 *                          retried by Paddle and a half-finished one converges.
 *
 * Environment (one name each, documented here because wrangler.toml is not changed yet):
 *   BILLING_ENABLED          "true" enables the handler; anything else, including unset, is off.
 *   PADDLE_WEBHOOK_SECRET    the notification destination's secret key. The same name is used for
 *                            the sandbox and for the live destination, each in its own Worker
 *                            environment. PADDLE_SANDBOX_WEBHOOK_SECRET is NOT read.
 *
 * The secret and the signature header are never logged: no log call in this module exists, and
 * neither value is put into a result, a notice or the store.
 */

import { DEFAULT_TOLERANCE_SECONDS, verifySignature } from "./signature.ts";
import {
  EVENT_STATUSES,
  isAllowedEventType,
  parseAdjustment,
  parseEnvelope,
  parseSubscription,
  parseTransaction,
  type Envelope,
} from "./events.ts";
import {
  ENTITLEMENT_STATUSES,
  EVENT_TTL_SECONDS,
  STATE_KEYS,
  grantsAccess,
  isEntitlementStatus,
  isTransitionAllowed,
  type Entitlement,
  type EntitlementStatus,
} from "./store.ts";
import { highestPlan, planForPrice, type PaidPlanId } from "./plans.ts";
import type { BillingDeps, OwnerNoticeKind, OwnerNotice } from "./deps.ts";

export type BillingEnv = Record<string, unknown> & { BILLING_ENABLED?: string; PADDLE_WEBHOOK_SECRET?: string };

/** The flag is off unless BILLING_ENABLED is exactly "true". */
export function isBillingEnabled(env: BillingEnv | undefined): boolean {
  return env?.BILLING_ENABLED === "true";
}

/** The webhook secret from the env binding, or null when it is not set. */
export function webhookSecretFromEnv(env: BillingEnv | undefined): Uint8Array | null {
  const secret = env?.PADDLE_WEBHOOK_SECRET;
  return typeof secret === "string" && secret.length > 0 ? new TextEncoder().encode(secret) : null;
}

/** Largest body accepted. A Paddle event is a few KB; this bounds the HMAC and JSON work. */
export const MAX_BODY_BYTES = 256 * 1024;

export type RejectionReason = "unparsable_event" | "unknown_status" | "status_mismatch" | "invalid_transition";

export type WebhookOutcome =
  | { status: 404; kind: "disabled" }
  | { status: 503; kind: "not_configured" }
  | { status: 413; kind: "too_large" }
  | { status: 401; kind: "bad_signature" }
  | { status: 401; kind: "stale_timestamp" }
  | { status: 400; kind: "bad_payload" }
  /** Unknown event type: acknowledged so Paddle does not retry, with no state change. */
  | { status: 200; kind: "ignored" }
  /** An older snapshot than the one already stored: acknowledged, never applied over a newer state. */
  | { status: 200; kind: "superseded" }
  /** This event id was processed before: nothing is read or written beyond the marker. */
  | { status: 200; kind: "duplicate" }
  /** Allowlisted, but nothing in it changes an entitlement (nothing to map, or a type we only record). */
  | { status: 200; kind: "observed" }
  | { status: 200; kind: "applied" }
  | { status: 422; kind: "rejected"; reason: RejectionReason }
  /** The state or key store failed. Nothing is acknowledged, so Paddle delivers the event again. */
  | { status: 503; kind: "store_unavailable" };

const OK = { status: 200 } as const;

/**
 * Verifies and processes one delivery. `body` must be the raw request bytes: the signature covers
 * them exactly, so re-encoding a parsed body would break it.
 */
export async function processWebhook(
  input: { header: string | null; body: Uint8Array },
  env: BillingEnv,
  deps: BillingDeps,
): Promise<WebhookOutcome> {
  if (!isBillingEnabled(env)) return { status: 404, kind: "disabled" };
  const store = deps.store;
  const keys = deps.keys;
  if (!deps.secret || deps.secret.byteLength === 0 || !store || !keys) return { status: 503, kind: "not_configured" };
  if (input.body.byteLength > MAX_BODY_BYTES) return { status: 413, kind: "too_large" };

  const verdict = await verifySignature({
    header: input.header,
    body: input.body,
    secret: deps.secret,
    nowMs: deps.nowMs(),
    toleranceSeconds: deps.toleranceSeconds,
  });
  if (verdict === "not_configured") return { status: 503, kind: "not_configured" };
  if (verdict !== "ok") return { status: 401, kind: verdict };

  let payload: unknown;
  try {
    payload = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(input.body));
  } catch {
    return { status: 400, kind: "bad_payload" };
  }
  const event = parseEnvelope(payload);
  if (!event) return { status: 400, kind: "bad_payload" };
  if (!isAllowedEventType(event.eventType)) return { status: 200, kind: "ignored" };

  const markerKey = STATE_KEYS.event(event.eventId);
  if ((await store.get(markerKey)) !== null) return { status: 200, kind: "duplicate" };

  try {
    const outcome =
      event.eventType.startsWith("subscription.")
        ? await applySubscription(event, deps)
        : event.eventType === "transaction.completed"
          ? await applyTransaction(event, deps)
          : await recordOnly(event, deps);
    if (outcome.kind === "applied") {
      await store.put(
        markerKey,
        { event_id: event.eventId, event_type: event.eventType, processed_utc: new Date(deps.nowMs()).toISOString() },
        { ttlSeconds: EVENT_TTL_SECONDS },
      );
    }
    return outcome;
  } catch {
    // Deliberately no detail here: an error message can carry store output. The outcome says enough.
    return { status: 503, kind: "store_unavailable" };
  }
}

/** Request-shaped entry point for the route wiring. The response body carries the outcome kind only. */
export async function handlePaddleWebhook(request: Request, env: BillingEnv, deps: BillingDeps): Promise<Response> {
  const body = new Uint8Array(await request.arrayBuffer());
  const outcome = await processWebhook({ header: request.headers.get("paddle-signature"), body }, env, deps);
  return Response.json({ status: outcome.kind }, { status: outcome.status, headers: { "cache-control": "no-store" } });
}

/* ------------------------------------------------------------------ helpers */

async function record(
  deps: BillingDeps,
  kind: OwnerNoticeKind,
  event: Envelope,
  extra: Partial<OwnerNotice> = {},
): Promise<void> {
  await deps.notices.record({
    kind,
    eventId: event.eventId,
    eventType: event.eventType,
    occurredAtMs: event.occurredAtMs,
    recordedAt: new Date(deps.nowMs()).toISOString(),
    ...extra,
  });
}

/** The plan for a set of recurring prices: the highest mapped one, or null when none is in the catalog. */
function mapPlan(
  catalog: BillingDeps["catalog"],
  priceIds: readonly string[],
): { plan: PaidPlanId | null; unmapped: string[] } {
  const plans: PaidPlanId[] = [];
  const unmapped: string[] = [];
  for (const priceId of priceIds) {
    const plan = planForPrice(catalog, priceId);
    if (plan) plans.push(plan);
    else unmapped.push(priceId);
  }
  return { plan: plans.length === 0 ? null : (highestPlan(plans) as PaidPlanId), unmapped };
}

type AppliedOutcome = Extract<WebhookOutcome, { kind: "ignored" | "superseded" | "observed" | "applied" | "rejected" }>;

const rejected = (reason: RejectionReason): AppliedOutcome => ({ status: 422, kind: "rejected", reason });

/* ------------------------------------------------------------------ subscription events */

async function applySubscription(event: Envelope, deps: BillingDeps): Promise<AppliedOutcome> {
  const snapshot = parseSubscription(event.data);
  if (!snapshot) return rejected("unparsable_event");
  if (!isEntitlementStatus(snapshot.status)) {
    await record(deps, "unknown_subscription_status", event, {
      customerId: snapshot.customerId,
      subscriptionId: snapshot.id,
      status: snapshot.status,
    });
    return rejected("unknown_status");
  }
  const status: EntitlementStatus = snapshot.status;
  const announced = EVENT_STATUSES[event.eventType];
  if (announced && !announced.includes(status)) return rejected("status_mismatch");

  const key = STATE_KEYS.subscription(snapshot.id);
  const current = (await deps.store!.get<Entitlement>(key)) ?? null;
  // Paddle delivers out of order; an older snapshot is superseded, never applied over a newer one.
  if (current && event.occurredAtMs < current.occurred_at_ms) return { ...OK, kind: "superseded" };
  if (!isTransitionAllowed(current?.status ?? null, status)) return rejected("invalid_transition");

  const { plan, unmapped } = mapPlan(deps.catalog, snapshot.recurringPriceIds);
  if (unmapped.length > 0) await record(deps, "unmapped_price", event, { subscriptionId: snapshot.id, priceIds: unmapped });

  // Provisioning. A key is issued or re-planned only when the status grants access AND a plan is
  // mapped; a key that already serves this plan is left alone, so a retry or a no-change update
  // never calls the key store again.
  let keyId = current?.key_id ?? null;
  if (grantsAccess(status) && plan) {
    const alreadyServing = current !== null && current.key_id !== null && current.plan === plan && grantsAccess(current.status);
    if (!alreadyServing) {
      const issued = await deps.keys!.issue(snapshot.customerId, plan);
      await deps.keys!.setPlan(issued.keyId, plan);
      keyId = issued.keyId;
    }
  } else if (!grantsAccess(status) && keyId) {
    // Suspended rather than revoked: a canceled subscription is final, but the customer may buy a
    // new one, and a revoked key could never serve again. Hard revocation is a dispute decision
    // that belongs to the refund/chargeback work (not built).
    await deps.keys!.suspend(keyId);
  }

  const next: Entitlement = {
    subscription_id: snapshot.id,
    customer_id: snapshot.customerId,
    plan,
    status,
    current_period_end: snapshot.currentPeriodEnd,
    key_id: keyId,
    updated_utc: new Date(deps.nowMs()).toISOString(),
    occurred_at_ms: event.occurredAtMs,
  };
  await deps.store!.put(key, next);
  return { ...OK, kind: "applied" };
}

/* ------------------------------------------------------------------ transaction events */

/**
 * `transaction.completed`: payment succeeded. It provisions (issues the key, sets the plan) but
 * never decides a subscription status by itself. With no subscription record yet, the entitlement
 * is created as active: a completed transaction on a subscription means its first payment went
 * through. With a record, the status is left to the subscription events.
 */
async function applyTransaction(event: Envelope, deps: BillingDeps): Promise<AppliedOutcome> {
  const transaction = parseTransaction(event.data);
  if (!transaction) return rejected("unparsable_event");
  if (transaction.status !== "completed") return rejected("status_mismatch");

  const { plan, unmapped } = mapPlan(deps.catalog, transaction.recurringPriceIds);
  if (unmapped.length > 0) await record(deps, "unmapped_price", event, { priceIds: unmapped });
  if (!plan || !transaction.subscriptionId) return { ...OK, kind: "observed" };

  const key = STATE_KEYS.subscription(transaction.subscriptionId);
  const current = (await deps.store!.get<Entitlement>(key)) ?? null;
  // A transaction never re-opens access that a subscription status closed.
  if (current && !grantsAccess(current.status)) {
    await record(deps, "provision_blocked_status", event, {
      customerId: transaction.customerId,
      subscriptionId: transaction.subscriptionId,
      status: current.status,
    });
    return { ...OK, kind: "observed" };
  }

  let keyId = current?.key_id ?? null;
  const alreadyServing = current !== null && current.key_id !== null && current.plan === plan;
  if (!alreadyServing) {
    const issued = await deps.keys!.issue(transaction.customerId, plan);
    await deps.keys!.setPlan(issued.keyId, plan);
    keyId = issued.keyId;
  }

  const next: Entitlement = {
    subscription_id: transaction.subscriptionId,
    customer_id: transaction.customerId,
    plan,
    status: current?.status ?? "active",
    current_period_end: current?.current_period_end ?? null,
    key_id: keyId,
    updated_utc: new Date(deps.nowMs()).toISOString(),
    occurred_at_ms: current ? current.occurred_at_ms : event.occurredAtMs,
  };
  await deps.store!.put(key, next);
  return { ...OK, kind: "applied" };
}

/* ------------------------------------------------------------------ recorded only */

/**
 * `adjustment.*` (refunds, chargebacks, credits) and `customer.*`: acknowledged, no entitlement
 * change, no processed marker. Each adjustment is recorded as an owner notice so a refund is
 * visible in the store instead of silently ignored. Acting on refunds and chargebacks (suspend or
 * revoke, and the dispute policy behind it) is not built.
 */
async function recordOnly(event: Envelope, deps: BillingDeps): Promise<AppliedOutcome> {
  if (event.eventType.startsWith("adjustment.")) {
    const adjustment = parseAdjustment(event.data);
    if (!adjustment) return rejected("unparsable_event");
    await record(deps, "adjustment_unhandled", event, {
      adjustmentId: adjustment.id,
      customerId: adjustment.customerId,
      subscriptionId: adjustment.subscriptionId,
      status: adjustment.action + ":" + adjustment.status,
    });
  }
  return { ...OK, kind: "observed" };
}

/** Every status the state machine knows; exported so callers can validate configuration. */
export const BILLING_STATUSES: readonly EntitlementStatus[] = ENTITLEMENT_STATUSES;

export { DEFAULT_TOLERANCE_SECONDS as BILLING_SIGNATURE_TOLERANCE_SECONDS };
