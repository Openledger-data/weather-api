/**
 * Envelope and entity parsing for Paddle events: the smallest set of fields the lifecycle rules need.
 * Everything here reads a payload that has ALREADY passed signature verification; it still validates,
 * because a signed event can be a newer API version or a shape this code has not seen.
 *
 * Only identifiers and status values are ever read. Names, e-mail addresses, addresses and
 * `custom_data` are deliberately never touched (custom_data is free text that a customer can set
 * from Paddle.js).
 *
 * Shapes follow the documented example payloads in `fixtures/` (copied from the Paddle developer
 * docs on 2026-12-24, see `fixtures/manifest.json`). ID patterns are looser than the documented
 * `^evt_[a-z\d]{26}$` family so a longer or shorter id still parses; the character class stays
 * strict because ids become part of store keys.
 */

export type JsonObject = Record<string, unknown>;

const SUFFIX = "[a-z0-9]{10,40}";
export const ID_PATTERN = {
  event: new RegExp("^evt_" + SUFFIX + "$"),
  customer: new RegExp("^ctm_" + SUFFIX + "$"),
  subscription: new RegExp("^sub_" + SUFFIX + "$"),
  adjustment: new RegExp("^adj_" + SUFFIX + "$"),
  transaction: new RegExp("^txn_" + SUFFIX + "$"),
  price: new RegExp("^pri_" + SUFFIX + "$"),
} as const;

export function isRecord(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

const RFC3339 = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})$/;

/** Milliseconds since the epoch for an RFC 3339 timestamp with a zone, or null. Sub-millisecond digits are rounded. */
export function parseRfc3339Ms(value: unknown): number | null {
  if (typeof value !== "string") return null;
  const m = RFC3339.exec(value);
  if (!m) return null;
  const base = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6]));
  if (!Number.isFinite(base) || base < 0) return null;
  const fractionMs = m[7] ? Math.round(Number(m[7]) * 1000) : 0;
  const zone = m[8];
  const offsetMs = zone === "Z" ? 0 : (Number(zone.slice(1, 3)) * 60 + Number(zone.slice(4, 6))) * 60_000 * (zone[0] === "-" ? -1 : 1);
  return base + fractionMs - offsetMs;
}

/* ------------------------------------------------------------------ allowlist */

/**
 * The event types this module handles, listed exactly. Everything else is acknowledged (200) and
 * ignored with no state change, so a new Paddle event type can never act on an entitlement.
 *
 * `adjustment.*` and `customer.*` are acknowledged and recorded as owner notices only: acting on
 * refunds and chargebacks is not built in this milestone (see handler.ts).
 */
export const ALLOWED_EVENT_TYPES: ReadonlySet<string> = new Set([
  "subscription.created",
  "subscription.activated",
  "subscription.updated",
  "subscription.trialing",
  "subscription.past_due",
  "subscription.paused",
  "subscription.resumed",
  "subscription.canceled",
  "transaction.completed",
  "adjustment.created",
  "adjustment.updated",
  "customer.updated",
]);

export function isAllowedEventType(eventType: string): boolean {
  return ALLOWED_EVENT_TYPES.has(eventType);
}

/**
 * For the event types that announce one status, `data.status` must be that status. A payload whose
 * type and status disagree does not mean what its type says, so it is refused.
 * (`subscription.resumed` goes back to active or past_due, per the docs; created and updated
 * carry any status.)
 */
export const EVENT_STATUSES: Readonly<Record<string, readonly string[]>> = {
  "subscription.activated": ["active"],
  "subscription.canceled": ["canceled"],
  "subscription.past_due": ["past_due"],
  "subscription.paused": ["paused"],
  "subscription.resumed": ["active", "past_due"],
  "subscription.trialing": ["trialing"],
};

/* ------------------------------------------------------------------ envelope and entities */

/** The fields every event has regardless of type (`notification_id` is not used, so it is not read). */
export type Envelope = { eventId: string; eventType: string; occurredAtMs: number; data: JsonObject };

export function parseEnvelope(payload: unknown): Envelope | null {
  if (!isRecord(payload)) return null;
  const { event_id, event_type, occurred_at, data } = payload;
  if (typeof event_id !== "string" || !ID_PATTERN.event.test(event_id)) return null;
  if (typeof event_type !== "string" || !/^[a-z][a-z_]{1,48}\.[a-z][a-z_]{1,48}$/.test(event_type)) return null;
  const occurredAtMs = parseRfc3339Ms(occurred_at);
  if (occurredAtMs === null) return null;
  if (!isRecord(data)) return null;
  return { eventId: event_id, eventType: event_type, occurredAtMs, data };
}

/** A subscription event is a snapshot of the subscription entity; this is the part the rules use. */
export type SubscriptionSnapshot = {
  id: string;
  customerId: string;
  /** Documented: active | canceled | past_due | paused | trialing. Anything else is refused by the handler. */
  status: string;
  scheduledChange: { action: string; effectiveAt: string } | null;
  /** `current_billing_period.ends_at`, or null when Paddle sends no current period (paused, canceled). */
  currentPeriodEnd: string | null;
  /** Price ids of recurring items. Non-recurring (one-time) items do not decide the plan. */
  recurringPriceIds: string[];
};

export const UNPARSABLE_PRICE = "unparsable-price-id";

export function parseSubscription(data: JsonObject): SubscriptionSnapshot | null {
  const { id, customer_id, status, scheduled_change, items, current_billing_period } = data;
  if (typeof id !== "string" || !ID_PATTERN.subscription.test(id)) return null;
  if (typeof customer_id !== "string" || !ID_PATTERN.customer.test(customer_id)) return null;
  if (typeof status !== "string" || !/^[a-z_]{1,32}$/.test(status)) return null;
  if (!Array.isArray(items)) return null;

  const recurringPriceIds: string[] = [];
  for (const item of items) {
    if (!isRecord(item) || item.recurring !== true) continue;
    const priceId = isRecord(item.price) ? item.price.id : undefined;
    // A recurring item whose price id is missing or malformed still has to be looked at: keep a marker
    // so the plan mapping reports it as unmapped instead of silently ignoring something paid.
    recurringPriceIds.push(typeof priceId === "string" && ID_PATTERN.price.test(priceId) ? priceId : UNPARSABLE_PRICE);
  }

  let change: SubscriptionSnapshot["scheduledChange"] = null;
  if (scheduled_change !== null && scheduled_change !== undefined) {
    const raw = scheduled_change;
    if (!isRecord(raw) || typeof raw.action !== "string" || typeof raw.effective_at !== "string") return null;
    if (parseRfc3339Ms(raw.effective_at) === null) return null;
    change = { action: raw.action, effectiveAt: raw.effective_at };
  }

  let currentPeriodEnd: string | null = null;
  if (current_billing_period !== null && current_billing_period !== undefined) {
    if (!isRecord(current_billing_period) || parseRfc3339Ms(current_billing_period.ends_at) === null) return null;
    currentPeriodEnd = current_billing_period.ends_at as string;
  }

  return { id, customerId: customer_id, status, scheduledChange: change, currentPeriodEnd, recurringPriceIds };
}

/** A `transaction.completed` event. The transaction says what was paid, not the subscription status. */
export type TransactionSnapshot = {
  id: string;
  customerId: string;
  /** Null for a purchase that is not part of a subscription. */
  subscriptionId: string | null;
  /** Documented: draft | ready | paid | completed | canceled | past_due. */
  status: string;
  /** Price ids of the recurring items on the transaction. */
  recurringPriceIds: string[];
};

export function parseTransaction(data: JsonObject): TransactionSnapshot | null {
  const { id, customer_id, subscription_id, status, items } = data;
  if (typeof id !== "string" || !ID_PATTERN.transaction.test(id)) return null;
  if (typeof customer_id !== "string" || !ID_PATTERN.customer.test(customer_id)) return null;
  if (typeof status !== "string" || !/^[a-z_]{1,32}$/.test(status)) return null;
  if (!Array.isArray(items)) return null;
  const subscriptionId = typeof subscription_id === "string" && ID_PATTERN.subscription.test(subscription_id) ? subscription_id : null;

  const recurringPriceIds: string[] = [];
  for (const item of items) {
    const price = isRecord(item) && isRecord(item.price) ? item.price : null;
    // A recurring price carries a billing cycle; a one-time price does not.
    if (!price || !isRecord(price.billing_cycle)) continue;
    const priceId = typeof price.id === "string" && ID_PATTERN.price.test(price.id) ? price.id : UNPARSABLE_PRICE;
    recurringPriceIds.push(priceId);
  }
  return { id, customerId: customer_id, subscriptionId, status, recurringPriceIds };
}

/** An adjustment event. `action` says what it is; `status` how far it got. Parsed shape only in this milestone. */
export type AdjustmentSnapshot = {
  id: string;
  /** Documented: credit | refund | chargeback | chargeback_reverse | chargeback_warning | chargeback_warning_reverse | credit_reverse. */
  action: string;
  /** Documented: pending_approval | approved | rejected | reversed. */
  status: string;
  customerId: string | null;
  subscriptionId: string | null;
};

export function parseAdjustment(data: JsonObject): AdjustmentSnapshot | null {
  const { id, action, status, customer_id, subscription_id } = data;
  if (typeof id !== "string" || !ID_PATTERN.adjustment.test(id)) return null;
  if (typeof action !== "string" || !/^[a-z_]{1,48}$/.test(action)) return null;
  if (typeof status !== "string" || !/^[a-z_]{1,32}$/.test(status)) return null;
  const customerId = typeof customer_id === "string" && ID_PATTERN.customer.test(customer_id) ? customer_id : null;
  const subscriptionId = typeof subscription_id === "string" && ID_PATTERN.subscription.test(subscription_id) ? subscription_id : null;
  return { id, action, status, customerId, subscriptionId };
}
