/**
 * The provisioning seam. The webhook never creates or changes a key itself; it calls a KeyStore.
 *
 * Contract every implementation must hold (the lifecycle rules depend on all four):
 *  - `issue` is idempotent per customer: a second call returns the SAME key with `created: false`.
 *    This is what makes a Paddle retry after a partial failure converge instead of double-provisioning.
 *  - `setPlan` sets the plan and returns a suspended key to serving. It must never revive a revoked key.
 *  - `suspend` and `revoke` are safe to repeat.
 *  - No operation returns key material to the caller beyond an opaque `keyId`.
 */
import type { PlanId } from "./plans.ts";

export type KeyState = "active" | "suspended" | "revoked";
export type IssuedKey = { keyId: string; created: boolean };

export type KeyStore = {
  issue(customerId: string, plan: PlanId): Promise<IssuedKey>;
  setPlan(keyId: string, plan: PlanId): Promise<void>;
  suspend(keyId: string): Promise<void>;
  revoke(keyId: string): Promise<void>;
};

export class KeyStoreUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "KeyStoreUnavailableError";
  }
}

/**
 * ADAPTER STUB for the real KV-backed key store, which arrives with milestone M1-api-keys.
 *
 * It fails CLOSED: every operation rejects, so the webhook answers 5xx, Paddle retries, and no event
 * is ever acknowledged as provisioned when no key was written. Do not "fix" this by returning a
 * placeholder key id. Replace the body of this function in M1-api-keys and keep the contract above.
 */
export function kvKeyStore(_namespace: unknown): KeyStore {
  const refuse = (): Promise<never> =>
    Promise.reject(new KeyStoreUnavailableError("key store adapter is not implemented until milestone M1-api-keys"));
  return { issue: refuse, setPlan: refuse, suspend: refuse, revoke: refuse };
}

/** KV binding → the stub above, or null when the binding is absent. */
export function keyStoreFromBinding(binding: unknown): KeyStore | null {
  if (!binding || typeof (binding as { get?: unknown }).get !== "function" || typeof (binding as { put?: unknown }).put !== "function") {
    return null;
  }
  return kvKeyStore(binding);
}

/** In-memory implementation for tests. Key ids are synthetic; nothing here resembles a real key. */
export type MemoryKey = { keyId: string; customerId: string; plan: PlanId; state: KeyState };
export type KeyCall = { op: "issue" | "setPlan" | "suspend" | "revoke"; customerId?: string; keyId?: string; plan?: PlanId | null };

export function memoryKeyStore(): KeyStore & { keys: Map<string, MemoryKey>; byId: Map<string, MemoryKey>; calls: KeyCall[] } {
  const keys = new Map<string, MemoryKey>();
  const byId = new Map<string, MemoryKey>();
  const calls: KeyCall[] = [];
  return {
    keys,
    byId,
    calls,
    async issue(customerId: string, plan: PlanId): Promise<IssuedKey> {
      calls.push({ op: "issue", customerId, plan });
      const existing = keys.get(customerId);
      if (existing) return { keyId: existing.keyId, created: false };
      const key: MemoryKey = { keyId: "key_test_" + String(keys.size + 1).padStart(4, "0"), customerId, plan, state: "active" };
      keys.set(customerId, key);
      byId.set(key.keyId, key);
      return { keyId: key.keyId, created: true };
    },
    async setPlan(keyId: string, plan: PlanId): Promise<void> {
      calls.push({ op: "setPlan", keyId, plan });
      const key = byId.get(keyId);
      if (!key) throw new KeyStoreUnavailableError("unknown key id");
      if (key.state === "revoked") return; // contract: a plan change never revives a revoked key
      key.plan = plan;
      key.state = "active";
    },
    async suspend(keyId: string): Promise<void> {
      calls.push({ op: "suspend", keyId });
      const key = byId.get(keyId);
      if (!key) throw new KeyStoreUnavailableError("unknown key id");
      if (key.state === "revoked") return;
      key.state = "suspended";
    },
    async revoke(keyId: string): Promise<void> {
      calls.push({ op: "revoke", keyId });
      const key = byId.get(keyId);
      if (!key) throw new KeyStoreUnavailableError("unknown key id");
      key.state = "revoked";
    },
  };
}
