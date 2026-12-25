/**
 * Billing state store and the entitlement state machine.
 *
 * The store is a KV-shaped interface (get / put / delete by key, put with an optional TTL) with an
 * in-memory implementation for tests and a thin Cloudflare KV adapter. The real namespace arrives
 * with milestone M1-api-keys; nothing here has been run against a real one.
 *
 * A get/put store has no compare-and-swap, so nothing built on it may rely on "read, then write,
 * nobody else wrote in between". Every operation must converge when run twice.
 *
 * What is stored: Paddle identifiers, statuses, plan ids, an opaque key id and timestamps. Never
 * names, e-mail addresses, addresses or `custom_data`.
 */

import type { PlanId } from "./plans.ts";

export type KvStore = {
  get<T = unknown>(key: string): Promise<T | null>;
  /** Without `ttlSeconds` the value has no expiry. */
  put(key: string, value: unknown, options?: { ttlSeconds?: number }): Promise<void>;
  delete(key: string): Promise<void>;
};

/** Minimum TTL Cloudflare KV accepts; shorter values are raised to it by the adapter below. */
export const KV_MIN_TTL_SECONDS = 60;

/**
 * How long a processed event id is remembered. Paddle retries a failed delivery up to 60 times
 * over about two days (docs: "Handle retries"); this covers that many times over.
 */
export const EVENT_TTL_SECONDS = 60 * 60 * 24 * 30;

export const STATE_KEYS = {
  event: (eventId: string) => "evt:" + eventId,
  subscription: (subscriptionId: string) => "sub:" + subscriptionId,
  customer: (customerId: string) => "cust:" + customerId,
  notice: (kind: string, eventId: string) => "notice:" + kind + ":" + eventId,
} as const;

/* ------------------------------------------------------------------ entitlement state machine */

/** Documented subscription statuses. Anything else is refused, never guessed. */
export type EntitlementStatus = "active" | "trialing" | "past_due" | "paused" | "canceled";

export const ENTITLEMENT_STATUSES: readonly EntitlementStatus[] = ["active", "trialing", "past_due", "paused", "canceled"];

export function isEntitlementStatus(value: unknown): value is EntitlementStatus {
  return typeof value === "string" && (ENTITLEMENT_STATUSES as readonly string[]).includes(value);
}

export type Entitlement = {
  subscription_id: string;
  customer_id: string;
  /** Mapped plan, or null when no recurring price on the subscription is in the catalog. */
  plan: PlanId | null;
  status: EntitlementStatus;
  /** `current_billing_period.ends_at` of the newest applied snapshot; null when Paddle sends none. */
  current_period_end: string | null;
  /** Opaque id of the provisioned key, once one has been issued. Never key material. */
  key_id: string | null;
  /** Clock time (from deps) of the write that produced this record. */
  updated_utc: string;
  /** `occurred_at` of the newest snapshot applied. Older snapshots never overwrite it. */
  occurred_at_ms: number;
};

/**
 * Access by status, from the documented table ("Gate subscription access > Status"):
 * trialing and past_due are treated like active; paused and canceled give none.
 */
export function grantsAccess(status: EntitlementStatus): boolean {
  return status !== "paused" && status !== "canceled";
}

/**
 * Which status changes this code accepts.
 *
 * The one change the documented state diagram rules out is leaving `canceled`: it has no outgoing
 * edge, so a canceled subscription is never active, trialing, past_due or paused again (a returning
 * customer gets a new subscription). Between the other statuses every change is accepted, including
 * ones the diagram does not draw (trialing -> past_due, paused -> canceled), because each snapshot
 * is signature-verified and refusing a real change would leave the stored entitlement stale and
 * fail OPEN. A stricter table needs the complete transition set from Paddle first.
 *
 * `from === null` is a subscription with no record yet: the first snapshot seen can have any
 * status, because earlier events may have been missed or arrive later.
 */
export function isTransitionAllowed(from: EntitlementStatus | null, to: EntitlementStatus): boolean {
  if (from === "canceled") return to === "canceled";
  return true;
}

/* ------------------------------------------------------------------ stores */

/** In-memory implementation. Values are copied in and out so a test cannot mutate stored state by reference. */
export function memoryKvStore(nowMs: () => number = () => Date.now()): KvStore & {
  /** Every call in order: "get <key>", "put <key>" or "delete <key>". Lets a test prove nothing was touched. */
  calls: string[];
  entries: Map<string, { value: unknown; expiresAtMs: number | null }>;
  dump(): Record<string, unknown>;
} {
  const entries = new Map<string, { value: unknown; expiresAtMs: number | null }>();
  const calls: string[] = [];
  const live = (key: string) => {
    const entry = entries.get(key);
    if (entry && entry.expiresAtMs !== null && entry.expiresAtMs <= nowMs()) {
      entries.delete(key);
      return undefined;
    }
    return entry;
  };
  return {
    calls,
    entries,
    async get<T>(key: string): Promise<T | null> {
      calls.push("get " + key);
      const entry = live(key);
      return entry ? (structuredClone(entry.value) as T) : null;
    },
    async put(key: string, value: unknown, options?: { ttlSeconds?: number }): Promise<void> {
      calls.push("put " + key);
      entries.set(key, {
        value: structuredClone(value),
        expiresAtMs: options?.ttlSeconds === undefined ? null : nowMs() + options.ttlSeconds * 1000,
      });
    },
    async delete(key: string): Promise<void> {
      calls.push("delete " + key);
      entries.delete(key);
    },
    dump() {
      const out: Record<string, unknown> = {};
      for (const key of entries.keys()) {
        const entry = live(key);
        if (entry) out[key] = entry.value;
      }
      return out;
    },
  };
}

/** The part of a Cloudflare KV namespace this code uses. Lets tests pass a fake. */
export type KvNamespaceLike = {
  get(key: string, type: "json"): Promise<unknown>;
  put(key: string, value: string, options?: { expirationTtl?: number }): Promise<void>;
  delete(key: string): Promise<void>;
};

/** Cloudflare KV adapter. NOT exercised against a real namespace in this milestone. */
export function kvNamespaceStore(ns: KvNamespaceLike): KvStore {
  return {
    async get<T>(key: string): Promise<T | null> {
      return ((await ns.get(key, "json")) ?? null) as T | null;
    },
    async put(key: string, value: unknown, options?: { ttlSeconds?: number }): Promise<void> {
      if (options?.ttlSeconds === undefined) {
        await ns.put(key, JSON.stringify(value));
        return;
      }
      await ns.put(key, JSON.stringify(value), { expirationTtl: Math.max(KV_MIN_TTL_SECONDS, Math.ceil(options.ttlSeconds)) });
    },
    async delete(key: string): Promise<void> {
      await ns.delete(key);
    },
  };
}

/** KV binding → store, or null when the binding is absent (the Worker is not fully configured). */
export function kvStoreFromBinding(binding: unknown): KvStore | null {
  const candidate = binding as Partial<KvNamespaceLike> | null | undefined;
  if (!candidate || typeof candidate.get !== "function" || typeof candidate.put !== "function" || typeof candidate.delete !== "function") {
    return null;
  }
  return kvNamespaceStore(candidate as KvNamespaceLike);
}
